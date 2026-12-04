#!/usr/bin/env python3
# Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.
"""
generate_hardware_comparison.py -- 같은 버전 벤치마크를 두 하드웨어 간에 비교하는 HTML 보고서 생성기.

비교 항목: Per-core 스케일링(워커 수별 처리량), 아키텍처 비교(Per-core vs Shared),
affinity 효과, 코어 간 통신, 컴포넌트(마이크로) 성능.
Google Benchmark JSON -> 인터랙티브 HTML (Plotly.js). 표준 라이브러리만 사용.

Usage:
    python generate_hardware_comparison.py \\
        --data-dir=docs/apex_core/benchmark --version=v0.6.5.0 \\
        --target=R9-9950X-16C32T --reference=i7-14700-20C28T \\
        --analysis=docs/apex_core/benchmark/v0.6.5.0/R9-9950X-16C32T/comparison_analysis.json \\
        --output=docs/apex_core/benchmark/v0.6.5.0/R9-9950X-16C32T/benchmark_report.html
"""

import argparse
import html
import json
import math
import re
import sys
from pathlib import Path

# 컴포넌트(마이크로 + 단일 경로 통합) 벤치마크: (파일 stem, 표시 이름)
COMPONENT_STEMS = [
    ('spsc_queue', 'SPSC Queue'),
    ('mpsc_queue', 'MPSC Queue'),
    ('allocators', 'Allocators'),
    ('ring_buffer', 'RingBuffer'),
    ('frame_codec', 'FrameCodec'),
    ('serialization', 'Serialization'),
    ('dispatcher', 'Dispatcher'),
    ('timing_wheel', 'TimingWheel'),
    ('session_lifecycle', 'Session Lifecycle'),
    ('intrusive_vs_shared', 'intrusive_ptr vs shared_ptr'),
    ('frame_pipeline', 'Frame Pipeline'),
    ('session_throughput', 'Session Echo (TCP)'),
]

ARCH_FAMILIES = [
    ('BM_PerCore_Stateful', 'percore'),
    ('BM_Shared_Stateful', 'shared'),
    ('BM_Shared_LockFree_Stateful', 'lockfree'),
]

# bench_scaling_diagnostics: Per-core 워크로드의 병렬 구간만 측정 (UseManualTime)
DIAG_FAMILIES = [
    ('BM_Diag_PerCore_ParallelPhase', 'parallel'),
    ('BM_Diag_PerCore_ComputeOnly', 'compute'),
]

# bench_architecture_comparison의 배치 워크로드: post당 메시지 1,024개(64개), 병렬 구간만 측정 (UseManualTime)
BATCH_FAMILIES = [
    ('BM_PerCore_Batched', 'percore'),
    ('BM_Shared_Batched', 'shared'),
    ('BM_Shared_LockFree_Batched', 'lockfree'),
    ('BM_PerCore_Batched64', 'percore64'),
]

TIME_UNIT_NS = {'ns': 1.0, 'us': 1e3, 'ms': 1e6, 's': 1e9}


# ====================================================================
# Data loading
# ====================================================================

def load_hardware(data_dir, version, hardware):
    """{data_dir}/{version}/{hardware}/data/*.json 로드. (benchmarks dict, metadata dict) 반환."""
    data_path = Path(data_dir) / version / hardware / 'data'
    if not data_path.is_dir():
        sys.exit(f'Error: data directory not found: {data_path}')
    benches, meta = {}, {}
    for jf in sorted(data_path.glob('*.json')):
        with open(jf, encoding='utf-8') as f:
            doc = json.load(f)
        if jf.stem == 'metadata':
            meta = doc
        else:
            benches[jf.stem] = doc.get('benchmarks', [])
    if not benches:
        sys.exit(f'Error: no benchmark JSON in {data_path}')
    return benches, meta


def representative_runs(entries):
    """run_name -> 대표 측정값. 반복 측정이면 median 집계(간섭에 강함), 아니면 단일 iteration."""
    agg, its = {}, {}
    for b in entries:
        if b.get('error_occurred'):
            continue
        run = b.get('run_name', b['name'])
        if b.get('run_type') == 'aggregate':
            if b.get('aggregate_name') == 'median':
                agg[run] = b
        else:
            its.setdefault(run, []).append(b)
    result = {}
    for run, lst in its.items():
        if run in agg:
            result[run] = agg[run]
        elif len(lst) == 1:
            result[run] = lst[0]
        else:
            # 집계 없이 반복된 경우: real_time 평균
            merged = dict(lst[0])
            merged['real_time'] = sum(x['real_time'] for x in lst) / len(lst)
            result[run] = merged
    for run, b in agg.items():
        result.setdefault(run, b)
    return result


def time_ns(b):
    return b['real_time'] * TIME_UNIT_NS.get(b.get('time_unit', 'ns'), 1.0)


def scaling_series(benches, stem):
    """architecture_comparison[_affinity] -> {family_key: {workers: items_per_second}}."""
    out = {key: {} for _, key in ARCH_FAMILIES}
    for run, b in representative_runs(benches.get(stem, [])).items():
        for fam, key in ARCH_FAMILIES:
            m = re.match(rf'^{fam}/(\d+)(/real_time)?$', run)
            if m:
                out[key][int(m.group(1))] = b.get('items_per_second', 0.0)
    return {k: dict(sorted(v.items())) for k, v in out.items()}


def manual_series(benches, stem, families):
    """UseManualTime 스케일링 벤치 -> {key: {workers: items_per_second}}."""
    out = {key: {} for _, key in families}
    for run, b in representative_runs(benches.get(stem, [])).items():
        for fam, key in families:
            m = re.match(rf'^{fam}/(\d+)(/manual_time)?$', run)
            if m:
                out[key][int(m.group(1))] = b.get('items_per_second', 0.0)
    return {k: dict(sorted(v.items())) for k, v in out.items()}


def cross_core(benches):
    """affinity OFF/ON 별 RTT(ns), post 처리량(items/s)."""
    res = {}
    for mode, suffix in (('off', ''), ('on', '_affinity')):
        lat = representative_runs(benches.get('cross_core_latency' + suffix, []))
        tp = representative_runs(benches.get('cross_core_message_passing' + suffix, []))
        rtt = next((b.get('avg_rtt_ns') for b in lat.values() if 'avg_rtt_ns' in b), None)
        ips = next((b.get('items_per_second') for b in tp.values() if 'items_per_second' in b), None)
        res[mode] = {'rtt_ns': rtt, 'post_ips': ips}
    return res


def component_ratios(tgt, ref):
    """같은 이름의 측정끼리 속도 배수(ref 시간 / target 시간). >1 이면 target이 빠름."""
    rows = []
    for stem, label in COMPONENT_STEMS:
        t_runs = representative_runs(tgt.get(stem, []))
        r_runs = representative_runs(ref.get(stem, []))
        for run, tb in t_runs.items():
            rb = r_runs.get(run)
            if not rb:
                continue
            t_ns, r_ns = time_ns(tb), time_ns(rb)
            if t_ns <= 0 or r_ns <= 0:
                continue
            rows.append({'component': label, 'stem': stem, 'name': run,
                         'ref_ns': r_ns, 'tgt_ns': t_ns, 'ratio': r_ns / t_ns})
    return rows


def geomean(values):
    vals = [v for v in values if v > 0]
    if not vals:
        return None
    return math.exp(sum(math.log(v) for v in vals) / len(vals))


# ====================================================================
# Hardware descriptors
# ====================================================================

def describe(meta, label_override, hardware):
    """표시 이름, 코어 구성, 스케일링 마커(코어 계층 경계) 구성."""
    cpu = meta.get('cpu_name', hardware)
    label = label_override or meta.get('short_name') or hardware
    phys = int(meta.get('physical_cores') or 0)
    logical = int(meta.get('logical_cores') or 0)
    p_cores = int(meta.get('p_cores') or 0)
    e_cores = int(meta.get('e_cores') or 0)
    ccds = int(meta.get('ccd_count') or 0)

    markers = []
    if p_cores and e_cores:
        markers.append({'x': p_cores, 'text': f'{label} P-core {p_cores}개'})
    if ccds > 1 and phys:
        per = phys // ccds
        for i in range(1, ccds):
            markers.append({'x': per * i, 'text': f'{label} CCD 경계'})
    if phys:
        markers.append({'x': phys, 'text': f'{label} 물리 코어 {phys}'})

    if p_cores and e_cores:
        topo = f'{phys}C/{logical}T ({p_cores}P+{e_cores}E 하이브리드)'
    elif ccds > 1:
        topo = f'{phys}C/{logical}T (균일 코어, {ccds} CCD × {phys // ccds}코어)'
    else:
        topo = f'{phys}C/{logical}T (균일 코어)'

    caches = meta.get('caches', {})
    cache = ' / '.join(f'{k.upper()} {v}' for k, v in caches.items()) if isinstance(caches, dict) else '-'
    boost = meta.get('max_boost_mhz') or meta.get('max_boost_mhz_p')
    boost_txt = f'{boost / 1000:.1f} GHz' if boost else '-'
    if meta.get('max_boost_mhz_e'):
        boost_txt = f'P {meta["max_boost_mhz_p"] / 1000:.1f} / E {meta["max_boost_mhz_e"] / 1000:.1f} GHz'
    ram = f'{round(int(meta.get("total_ram_mb", 0)) / 1024)} GB' if meta.get('total_ram_mb') else '-'
    if meta.get('ram_type'):
        ram += f' {meta["ram_type"]}'
        if meta.get('ram_speed_mhz'):
            ram += f'-{meta["ram_speed_mhz"]}'
    return {
        'label': label, 'cpu': cpu, 'hardware': hardware, 'physical': phys, 'logical': logical,
        'topology': topo, 'cache': cache, 'boost': boost_txt, 'ram': ram,
        'compiler': meta.get('compiler', '-'), 'os': meta.get('os', '-'),
        'date': meta.get('date', '-'), 'markers': markers,
    }


# ====================================================================
# HTML helpers
# ====================================================================

def esc(s):
    return html.escape(str(s), quote=True)


def fmt_m(ips):
    return '-' if ips is None else f'{ips / 1e6:.2f}'


def fmt_x(v, digits=2):
    return '-' if v is None else f'{v:.{digits}f}×'


def fmt_pct(v):
    return '-' if v is None else f'{v:+.1f}%'


def fmt_time(ns):
    if ns is None:
        return '-'
    if ns >= 1e6:
        return f'{ns / 1e6:.2f} ms'
    if ns >= 1e3:
        return f'{ns / 1e3:.2f} µs'
    return f'{ns:.2f} ns'


def table(headers, rows, num_cols=()):
    head = ''.join(f'<th>{esc(h)}</th>' for h in headers)
    body = ''
    for r in rows:
        cells = ''
        for i, c in enumerate(r):
            cls = ' class="num"' if i in num_cols else ''
            cells += f'<td{cls}>{esc(c)}</td>'
        body += f'<tr>{cells}</tr>'
    return f'<table class="data"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>'


def table_view(inner):
    return f'<details class="tbl"><summary>표로 보기</summary>{inner}</details>'


def analysis_block(an, key):
    txt = an.get(key)
    if not txt:
        return ''
    if isinstance(txt, list):
        items = ''.join(f'<li>{t}</li>' for t in txt)
        return f'<div class="analysis"><ul>{items}</ul></div>'
    return f'<div class="analysis">{txt}</div>'


# ====================================================================
# Report assembly
# ====================================================================

def build(tgt_b, tgt_m, ref_b, ref_m, an, version, labels):
    T = describe(tgt_m, labels[0], labels[2])
    R = describe(ref_m, labels[1], labels[3])

    scaling = {
        hw: {mode: scaling_series(b, 'architecture_comparison' + ('_affinity' if mode == 'on' else ''))
             for mode in ('off', 'on')}
        for hw, b in (('target', tgt_b), ('reference', ref_b))
    }
    def suffix(mode):
        return '_affinity' if mode == 'on' else ''

    diag = {mode: manual_series(tgt_b, 'scaling_diagnostics' + suffix(mode), DIAG_FAMILIES) for mode in ('off', 'on')}
    has_diag = any(diag[m][k] for m in diag for k in diag[m])
    batch = {mode: manual_series(tgt_b, 'architecture_comparison' + suffix(mode), BATCH_FAMILIES)
             for mode in ('off', 'on')}
    has_batch = any(batch[m][k] for m in batch for k in batch[m])
    cross = {'target': cross_core(tgt_b), 'reference': cross_core(ref_b)}
    comp_rows = component_ratios(tgt_b, ref_b)
    comp_groups = []
    for stem, label in COMPONENT_STEMS:
        rs = [r['ratio'] for r in comp_rows if r['stem'] == stem]
        if rs:
            comp_groups.append({'component': label, 'ratio': geomean(rs), 'n': len(rs)})
    comp_all = geomean([r['ratio'] for r in comp_rows])

    def speedup(series, n):
        if not series or 1 not in series or n not in series or series[1] <= 0:
            return None
        return series[n] / series[1]

    # 공통 최대 워커 수 (두 하드웨어 모두 측정한 Per-core 포인트 중 최대)
    common = sorted(set(scaling['target']['on']['percore']) & set(scaling['reference']['on']['percore']))
    n_cmp = common[-1] if common else None

    def tile(label, value, sub):
        return (f'<div class="tile"><div class="tile-label">{esc(label)}</div>'
                f'<div class="tile-value">{esc(value)}</div><div class="tile-sub">{esc(sub)}</div></div>')

    tiles = ''
    if n_cmp:
        t_sp = speedup(scaling['target']['on']['percore'], n_cmp)
        r_sp = speedup(scaling['reference']['on']['percore'], n_cmp)
        tiles += tile(f'Per-core 확장률 · {n_cmp}워커 (1워커 대비)', fmt_x(t_sp, 1),
                      f'{R["label"]} {fmt_x(r_sp, 1)} · 선형 {n_cmp}×')
        t_ips = scaling['target']['on']['percore'].get(n_cmp)
        r_ips = scaling['reference']['on']['percore'].get(n_cmp)
        tiles += tile(f'Per-core 처리량 · {n_cmp}워커', f'{fmt_m(t_ips)}M msg/s',
                      f'{R["label"]} {fmt_m(r_ips)}M msg/s')
    n_batch = T['physical'] if has_batch and T['physical'] in batch['on']['percore'] else None
    if n_batch:
        tiles += tile(f'{T["label"]} · 1,024개 묶음 Per-core 확장률 · {n_batch}워커',
                      fmt_x(speedup(batch['on']['percore'], n_batch), 1),
                      f'메시지당 post {fmt_x(speedup(scaling["target"]["on"]["percore"], n_batch), 1)} · 선형 {n_batch}×')
    t_rtt = cross['target']['on']['rtt_ns']
    r_rtt = cross['reference']['on']['rtt_ns']
    tiles += tile('코어 간 왕복 지연 (affinity ON)', fmt_time(t_rtt), f'{R["label"]} {fmt_time(r_rtt)}')
    tiles += tile(f'컴포넌트 속도 ({R["label"]} 대비, 기하평균)', fmt_x(comp_all), f'{len(comp_rows)}개 측정 항목')

    # ── 환경 표 ──
    env_rows = [
        ('CPU', T['cpu'], R['cpu']),
        ('코어 구성', T['topology'], R['topology']),
        ('최대 부스트', T['boost'], R['boost']),
        ('캐시', T['cache'], R['cache']),
        ('메모리', T['ram'], R['ram']),
        ('컴파일러', T['compiler'], R['compiler']),
        ('OS', T['os'], R['os']),
        ('측정일', T['date'], R['date']),
    ]
    env_html = table(['항목', T['label'], R['label']], env_rows)

    # ── 스케일링 표 ──
    def scaling_table(mode):
        rows = []
        for hw, d in (('target', T), ('reference', R)):
            s = scaling[hw][mode]['percore']
            for n, ips in s.items():
                sp = speedup(s, n)
                rows.append((d['label'], n, fmt_m(ips), fmt_x(sp), f'{sp / n * 100:.0f}%' if sp else '-'))
        return table(['CPU', '워커', '처리량 (M msg/s)', '확장률', '효율 (확장률/워커)'], rows, num_cols=(1, 2, 3, 4))

    # ── 아키텍처 표 ──
    def arch_table():
        rows = []
        for hw, d in (('target', T), ('reference', R)):
            for mode in ('off', 'on'):
                fam = scaling[hw][mode]
                for n, pc in fam['percore'].items():
                    sh = fam['shared'].get(n)
                    lf = fam['lockfree'].get(n)
                    rows.append((d['label'], mode.upper(), n, fmt_m(pc), fmt_m(sh), fmt_m(lf),
                                 fmt_x(pc / sh) if sh else '-'))
        return table(['CPU', 'affinity', '워커', 'Per-core', 'Shared (64-shard)', 'Shared (lock-free)',
                      'Per-core ÷ Shared'], rows, num_cols=(2, 3, 4, 5, 6))

    # ── affinity 표 ──
    def affinity_rows():
        rows = []
        for hw, d in (('target', T), ('reference', R)):
            off = scaling[hw]['off']['percore']
            on = scaling[hw]['on']['percore']
            for n in sorted(set(off) & set(on)):
                rows.append((d['label'], n, fmt_m(off[n]), fmt_m(on[n]),
                             fmt_pct((on[n] / off[n] - 1) * 100 if off[n] else None)))
        return table(['CPU', '워커', 'OFF (M msg/s)', 'ON (M msg/s)', 'ON 변화'], rows, num_cols=(1, 2, 3, 4))

    # ── 확장 한계 분해 표 (target 전용) ──
    def diag_table():
        def cell(series, n):
            v = series.get(n)
            return f'{fmt_m(v)} ({fmt_x(speedup(series, n))})' if v else '-'

        rows = []
        for mode in ('off', 'on'):
            cols = [scaling['target'][mode]['percore'], diag[mode]['parallel'], batch[mode]['percore64'],
                    batch[mode]['percore'], diag[mode]['compute']]
            for n in sorted(set().union(*cols)):
                rows.append((mode.upper(), n, *(cell(s, n) for s in cols)))
        return table(['affinity', '워커', '전체', '병렬 구간', '64개 묶음', '1,024개 묶음', '연산만'],
                     rows, num_cols=(1, 2, 3, 4, 5, 6)) + '<p class="tbl-cap">M msg/s (1워커 대비 배수)</p>'

    # ── 배치 워크로드 아키텍처 표 (target 전용) ──
    def batch_table():
        rows = []
        for mode in ('off', 'on'):
            fam = batch[mode]
            for n in sorted(set(fam['percore']) | set(fam['shared']) | set(fam['lockfree'])):
                pc, sh, lf = fam['percore'].get(n), fam['shared'].get(n), fam['lockfree'].get(n)
                rows.append((mode.upper(), n, fmt_m(pc), fmt_x(speedup(fam['percore'], n)), fmt_m(sh), fmt_m(lf),
                             fmt_x(pc / sh) if pc and sh else '-'))
        return table(['affinity', '워커', 'Per-core (M msg/s)', 'Per-core 확장률', 'Shared (64-shard)',
                      'Shared (lock-free)', 'Per-core ÷ Shared'], rows, num_cols=(1, 2, 3, 4, 5, 6))

    def cross_rows():
        rows = []
        for hw, d in (('target', T), ('reference', R)):
            for mode in ('off', 'on'):
                c = cross[hw][mode]
                rows.append((d['label'], mode.upper(), fmt_time(c['rtt_ns']), fmt_m(c['post_ips'])))
        return table(['CPU', 'affinity', '왕복 지연 (RTT)', 'Post 처리량 (M msg/s)'], rows, num_cols=(2, 3))

    comp_table = table(
        ['컴포넌트', '측정 항목', R['label'], T['label'], f'{T["label"]} 속도 배수'],
        [(r['component'], r['name'], fmt_time(r['ref_ns']), fmt_time(r['tgt_ns']), fmt_x(r['ratio']))
         for r in comp_rows],
        num_cols=(2, 3, 4))

    embed = {
        'target': {'label': T['label'], 'physical': T['physical'], 'logical': T['logical'],
                   'markers': T['markers']},
        'reference': {'label': R['label'], 'physical': R['physical'], 'logical': R['logical'],
                      'markers': R['markers']},
        'scaling': scaling,
        'diag': diag if has_diag else None,
        'batch': batch if has_batch else None,
        'cross': cross,
        'components': comp_groups,
    }

    nav = [
        ('sec-summary', '요약'),
        ('sec-env', '테스트 환경'),
        ('sec-scaling', 'Per-core 스케일링'),
    ] + ([('sec-diag', '확장 한계 분해')] if has_diag else []) + (
        [('sec-batch', '배치 워크로드')] if has_batch else []) + [
        ('sec-arch', '아키텍처 비교'),
        ('sec-affinity', 'Affinity 효과'),
        ('sec-cross', '코어 간 통신'),
        ('sec-components', '컴포넌트 성능'),
        ('sec-conclusion', '결론'),
    ]
    nav_html = '\n'.join(f'<a href="#{i}" class="nav-item">{esc(t)}</a>' for i, t in nav)

    diag_html = ''
    if has_diag:
        diag_html = f'''
<section id="sec-diag">
  <h2>확장 한계 분해</h2>
  <p class="lead">{esc(T['label'])} 전용 진단. 같은 Per-core 워크로드를 측정 범위와 묶음 크기를 바꿔 다시 잰다.
  <b>병렬 구간</b>: 준비를 마친 워커를 동시에 출발시켜 마지막 워커가 끝날 때까지. 메시지마다 post.
  <b>64개·1,024개 묶음</b>: 같은 측정에서 post 하나에 메시지 64개·1,024개 (1,024는 CoreEngine drain 한도).
  <b>연산만</b>: asio 없이 세션 조회와 상태 갱신만. 표의 <b>전체</b>는 위 Per-core 차트 값(하네스 포함)이다.</p>
  <div class="card"><div id="chart-diag" class="chart" style="height:440px"></div>
    {table_view(diag_table())}
  </div>
  {analysis_block(an, 'diagnostics')}
</section>
'''

    batch_html = ''
    if has_batch:
        batch_html = f'''
<section id="sec-batch">
  <h2>배치 워크로드</h2>
  <p class="lead">{esc(T['label'])} 전용. post 하나에 메시지 1,024개를 담고, 준비를 마친 워커를 동시에 출발시켜 병렬 구간만 잰다.
  세 아키텍처 모두 같은 방식이고 세션 상태는 캐시 라인에 맞췄다. Shared는 io_context 하나를 모든 워커가 함께 돌린다.</p>
  <div class="card"><div id="chart-batch" class="chart" style="height:440px"></div>
    {table_view(batch_table())}
  </div>
  {analysis_block(an, 'batched')}
</section>
'''

    title = f'{T["label"]} vs {R["label"]} — 스케일링 비교'
    body = f'''
<header class="header-bar">
  <div class="header-content">
    <div class="header-left">
      <span class="header-title">Apex Core</span>
      <span class="header-subtitle">하드웨어 비교 보고서</span>
    </div>
    <div class="header-right">
      <span class="chip">{esc(version)}</span>
      <span class="chip chip-t"><i class="key key-t"></i>{esc(T['label'])}</span>
      <span class="vs">vs</span>
      <span class="chip chip-r"><i class="key key-r"></i>{esc(R['label'])}</span>
    </div>
  </div>
</header>
<nav class="sidebar">
  <div class="nav-label">SECTIONS</div>
  {nav_html}
  <a href="../../" class="nav-back">← 벤치마크 허브</a>
</nav>
<main class="main">

<section id="sec-summary">
  <h2>요약</h2>
  <div class="tiles">{tiles}</div>
  {analysis_block(an, 'summary')}
</section>

<section id="sec-env">
  <h2>테스트 환경</h2>
  <div class="card">{env_html}</div>
  {analysis_block(an, 'method')}
</section>

<section id="sec-scaling">
  <h2>Per-core 스케일링</h2>
  <p class="lead">각 워커가 자기 io_context와 세션 맵만 쓰는 shared-nothing 모델. 워커당 메시지 수가 같아서 이상적이면 처리량이 워커 수에 비례한다.</p>
  <div class="card"><div id="chart-speedup" class="chart" style="height:440px"></div></div>
  <div class="card"><div id="chart-throughput" class="chart" style="height:440px"></div>
    {table_view(scaling_table('off').replace('<table', '<table data-mode="off"') + '<p class="tbl-cap">affinity OFF</p>' + scaling_table('on') + '<p class="tbl-cap">affinity ON</p>')}
  </div>
  {analysis_block(an, 'scaling')}
</section>
{diag_html}{batch_html}
<section id="sec-arch">
  <h2>아키텍처 비교</h2>
  <p class="lead">같은 상태 기반 워크로드를 Per-core(코어별 io_context), Shared(단일 io_context + 64-shard mutex), Shared lock-free(단일 io_context + concurrent_flat_map)로 처리.</p>
  <div class="card"><div id="chart-arch" class="chart" style="height:440px"></div>
    {table_view(arch_table())}
  </div>
  {analysis_block(an, 'architecture')}
</section>

<section id="sec-affinity">
  <h2>Affinity 효과</h2>
  <p class="lead">--affinity=on: 워커를 물리 코어에 1:1 고정 (물리 코어 수를 넘는 워커는 고정하지 않음).</p>
  <div class="card"><div id="chart-affinity" class="chart" style="height:400px"></div>
    {table_view(affinity_rows())}
  </div>
  {analysis_block(an, 'affinity')}
</section>

<section id="sec-cross">
  <h2>코어 간 통신</h2>
  <div class="grid2">
    <div class="card"><div id="chart-rtt" class="chart" style="height:360px"></div></div>
    <div class="card"><div id="chart-post" class="chart" style="height:360px"></div></div>
  </div>
  <div class="card">{table_view(cross_rows())}</div>
  {analysis_block(an, 'cross_core')}
</section>

<section id="sec-components">
  <h2>컴포넌트 성능</h2>
  <p class="lead">같은 이름의 측정끼리 실행 시간 비율({esc(R['label'])} 시간 ÷ {esc(T['label'])} 시간). 1보다 크면 {esc(T['label'])}가 빠르다. 컴포넌트별 기하평균.</p>
  <div class="card">
    <div class="legend-html"><span><i class="sw sw-t"></i>{esc(T['label'])} 우세</span><span><i class="sw sw-r"></i>{esc(R['label'])} 우세</span></div>
    <div id="chart-components" class="chart" style="height:480px"></div>
    {table_view(comp_table)}
  </div>
  {analysis_block(an, 'components')}
</section>

<section id="sec-conclusion">
  <h2>결론</h2>
  {analysis_block(an, 'conclusion')}
</section>

<footer class="foot">Apex Core · {esc(version)} · {esc(T['hardware'])} vs {esc(R['hardware'])} · generate_hardware_comparison.py</footer>
</main>
'''
    return (HTML_TEMPLATE
            .replace('__TITLE__', esc(title))
            .replace('__CSS__', CSS)
            .replace('__BODY__', body)
            .replace('__DATA__', json.dumps(embed, ensure_ascii=False))
            .replace('__JS__', JS))


HTML_TEMPLATE = '''<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__TITLE__</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>
__CSS__
</style>
</head>
<body>
__BODY__
<script>
const D = __DATA__;
__JS__
</script>
</body>
</html>
'''

CSS = r'''
:root {
  --bg: #0F172A; --card: #1E293B; --text: #F1F5F9; --text-sec: #94A3B8;
  --border: rgba(255,255,255,0.06); --accent: #D4A843; --improve: #34D399;
  --series-t: #338ced; --series-r: #e76624; --sidebar-w: 210px;
}
*, *::before, *::after { margin: 0; padding: 0; box-sizing: border-box; }
body { font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; background: var(--bg);
  color: var(--text); line-height: 1.65; }
.header-bar { position: fixed; top: 0; left: 0; right: 0; height: 60px; z-index: 1000;
  background: linear-gradient(135deg, #0F172A 0%, #1B3A5C 100%); border-bottom: 1px solid var(--border);
  display: flex; align-items: center; }
.header-content { width: 100%; padding: 0 24px 0 calc(var(--sidebar-w) + 24px);
  display: flex; justify-content: space-between; align-items: center; gap: 16px; }
.header-left { display: flex; align-items: baseline; gap: 12px; }
.header-title { font-size: 20px; font-weight: 800; }
.header-subtitle { font-size: 14px; font-weight: 700; color: var(--accent); }
.header-right { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.chip { font-size: 13px; font-weight: 600; background: rgba(255,255,255,0.08); padding: 3px 12px; border-radius: 6px;
  display: inline-flex; align-items: center; gap: 6px; }
.vs { color: var(--text-sec); font-size: 12px; }
.key { display: inline-block; width: 14px; height: 3px; border-radius: 2px; }
.key-t { background: var(--series-t); } .key-r { background: var(--series-r); }
.legend-html { display: flex; gap: 18px; justify-content: flex-end; font-size: 12px; color: var(--text); }
.legend-html span { display: inline-flex; align-items: center; gap: 6px; }
.sw { display: inline-block; width: 12px; height: 12px; border-radius: 3px; }
.sw-t { background: var(--series-t); } .sw-r { background: var(--series-r); }
.sidebar { position: fixed; top: 60px; left: 0; width: var(--sidebar-w); height: calc(100vh - 60px);
  border-right: 1px solid var(--border); padding: 20px 0; overflow-y: auto; }
.nav-label { font-size: 11px; font-weight: 800; color: var(--text-sec); letter-spacing: 1.5px; padding: 6px 20px; }
.nav-item { display: block; padding: 7px 20px 7px 24px; font-size: 13px; color: var(--text-sec); text-decoration: none;
  border-left: 3px solid transparent; }
.nav-item:hover { color: var(--text); background: rgba(255,255,255,0.04); }
.nav-item.active { color: var(--improve); border-left-color: var(--improve); background: rgba(52,211,153,0.05); }
.nav-back { display: block; margin: 24px 20px 0; font-size: 12px; color: var(--text-sec); text-decoration: none; }
.main { margin-left: var(--sidebar-w); padding: 88px 40px 64px; max-width: 1280px; }
section { margin-bottom: 56px; scroll-margin-top: 80px; }
h2 { font-size: 22px; font-weight: 800; margin-bottom: 14px; padding-bottom: 8px; border-bottom: 1px solid var(--border); }
.lead { color: var(--text-sec); font-size: 14px; margin-bottom: 14px; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; margin-bottom: 16px; }
.grid2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.grid2 .card { margin-bottom: 0; }
.grid2 + .card { margin-top: 16px; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 16px; }
.tile { background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px 18px; }
.tile-label { font-size: 12px; color: var(--text-sec); margin-bottom: 6px; }
.tile-value { font-size: 30px; font-weight: 700; line-height: 1.2; }
.tile-sub { font-size: 12px; color: var(--text-sec); margin-top: 6px; }
.analysis { background: rgba(255,255,255,0.03); border-left: 3px solid var(--accent); border-radius: 0 8px 8px 0;
  padding: 14px 18px; font-size: 14px; color: #CBD5E1; }
.analysis b { color: var(--text); }
.analysis ul { padding-left: 18px; } .analysis li { margin: 4px 0; }
table.data { width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 8px; }
table.data th { text-align: left; color: var(--text-sec); font-weight: 600; padding: 6px 10px; border-bottom: 1px solid rgba(255,255,255,0.12); }
table.data td { padding: 5px 10px; border-bottom: 1px solid var(--border); }
table.data td.num { text-align: right; font-variant-numeric: tabular-nums; }
details.tbl { margin-top: 10px; }
details.tbl summary { cursor: pointer; font-size: 13px; color: var(--text-sec); }
details.tbl summary:hover { color: var(--text); }
.tbl-cap { font-size: 12px; color: var(--text-sec); margin: 4px 0 12px; }
.foot { margin-top: 40px; font-size: 12px; color: #64748B; }
@media (max-width: 900px) {
  .sidebar { display: none; } .main { margin-left: 0; padding: 80px 16px 48px; }
  .header-content { padding: 0 16px; } .grid2 { grid-template-columns: 1fr; }
}
'''

JS = r'''
const SURFACE = '#1E293B';
const INK = '#F1F5F9', INK2 = '#94A3B8', GRID = 'rgba(255,255,255,0.08)', REF = '#64748B';
const COLOR = { target: '#338ced', reference: '#e76624', percore: '#00a888', shared: '#d28e05', lockfree: '#9887ef' };
const LABEL = { target: D.target.label, reference: D.reference.label };
const ARCH_NAME = { percore: 'Per-core', shared: 'Shared (64-shard)', lockfree: 'Shared (lock-free)' };
const CONFIG = { responsive: true, displayModeBar: false };

function axis(extra) {
  return Object.assign({ gridcolor: GRID, linecolor: 'rgba(255,255,255,0.15)', zeroline: false,
    tickfont: { color: INK2, size: 12 }, title: { font: { color: INK2, size: 12 } } }, extra || {});
}
function baseLayout(extra) {
  return Object.assign({
    paper_bgcolor: SURFACE, plot_bgcolor: SURFACE,
    font: { family: 'system-ui, -apple-system, "Segoe UI", sans-serif', color: INK2 },
    margin: { l: 64, r: 28, t: 92, b: 56 },
    // 제목(컨테이너 최상단) → 범례(플롯 바로 위) 순서로 겹치지 않게 배치
    legend: { orientation: 'h', x: 0, xanchor: 'left', y: 1.02, yanchor: 'bottom', font: { color: INK, size: 12 } },
    hoverlabel: { bgcolor: '#0F172A', bordercolor: 'rgba(255,255,255,0.15)', font: { color: INK, size: 12 } },
  }, extra || {});
}
function title(text) {
  return { text: text, x: 0.01, xanchor: 'left', y: 0.985, yanchor: 'top', yref: 'container',
    font: { color: INK, size: 15 } };
}
// 서브플롯 이름: 플롯 영역 안쪽 좌상단
function panelLabel(xa, text) {
  return { xref: xa + ' domain', yref: 'paper', x: 0.01, y: 0.99, xanchor: 'left', yanchor: 'top',
    showarrow: false, text: text, font: { size: 13, color: INK } };
}
function pts(obj) {
  const xs = Object.keys(obj).map(Number).sort((a, b) => a - b);
  return { x: xs, y: xs.map(k => obj[k]) };
}
function line(name, color, x, y, extra) {
  return Object.assign({
    type: 'scatter', mode: 'lines+markers', name: name, x: x, y: y,
    line: { color: color, width: 2, shape: 'linear' },
    marker: { color: color, size: 8, line: { color: SURFACE, width: 2 } },
  }, extra || {});
}
function speedups(series) {
  const p = pts(series);
  const base = series[1];
  return { x: p.x, y: p.y.map(v => base ? v / base : null) };
}
function workerTicks() {
  const s = new Set();
  ['target', 'reference'].forEach(hw => ['off', 'on'].forEach(m =>
    Object.keys(D.scaling[hw][m].percore).forEach(k => s.add(Number(k)))));
  return Array.from(s).sort((a, b) => a - b);
}
const TICKS = workerTicks();
const XMAX = Math.max.apply(null, TICKS);

// 코어 계층 마커 (같은 x는 한 줄로 합침). list 생략 시 두 하드웨어 모두
function markerShapes(xref, list) {
  const byX = {};
  (list || D.target.markers.concat(D.reference.markers)).forEach(m => {
    if (m.x <= XMAX) (byX[m.x] = byX[m.x] || []).push(m.text);
  });
  const shapes = [], notes = [];
  Object.keys(byX).forEach(x => {
    shapes.push({ type: 'line', xref: xref, yref: 'paper', x0: +x, x1: +x, y0: 0, y1: 1,
      line: { color: 'rgba(148,163,184,0.35)', width: 1 } });
    // 라벨은 플롯 하단 안쪽 (곡선이 지나지 않는 영역)
    notes.push({ xref: xref, yref: 'paper', x: +x, y: 0.02, xanchor: 'left', yanchor: 'bottom', xshift: 4,
      showarrow: false, text: byX[x].join('<br>'), font: { size: 10, color: INK2 }, align: 'left' });
  });
  return { shapes, notes };
}
function smtShape(xref) {
  const p = D.target.physical;
  if (!p || XMAX <= p) return [];
  return [{ type: 'rect', xref: xref, yref: 'paper', x0: p, x1: XMAX + 0.5, y0: 0, y1: 1,
    fillcolor: 'rgba(148,163,184,0.06)', line: { width: 0 }, layer: 'below' }];
}
function endLabel(xref, yref, x, y, text) {
  return { xref: xref, yref: yref, x: x, y: y, text: text, showarrow: false, xanchor: 'left', xshift: 8,
    font: { size: 11, color: INK } };
}
// 끝값 라벨 충돌 방지: y 범위의 7% 안에 이미 라벨이 있으면 생략 (범례·툴팁·표가 대신 전달)
function dedupeLabels(labels, span) {
  const kept = [];
  labels.slice().sort((a, b) => b.y - a.y).forEach(l => {
    if (kept.every(k => k.xref !== l.xref || Math.abs(k.y - l.y) > span * 0.07)) kept.push(l);
  });
  return kept;
}

// ── 1/2. Per-core 확장률·처리량 (small multiples: affinity OFF | ON) ──
function scalingPanels(id, ttl, yTitle, valueOf, labelOf, hoverFmt, withIdeal) {
  const traces = [], ends = [], shapes = [], notes = [];
  let ymax = withIdeal ? XMAX : 0;
  [['off', 'x', 'y'], ['on', 'x2', 'y2']].forEach(([mode, xa, ya], i) => {
    if (withIdeal) {
      traces.push({ type: 'scatter', mode: 'lines', name: '이상적 선형 (배수 = 워커 수)', x: [1, XMAX], y: [1, XMAX],
        xaxis: xa, yaxis: ya, line: { color: REF, width: 1.5, dash: 'dash' }, hoverinfo: 'skip',
        legendgroup: 'ideal', showlegend: i === 0 });
    }
    ['target', 'reference'].forEach(hw => {
      const s = valueOf(D.scaling[hw][mode].percore);
      if (!s.x.length) return;
      ymax = Math.max(ymax, ...s.y);
      traces.push(line(LABEL[hw], COLOR[hw], s.x, s.y, {
        xaxis: xa, yaxis: ya, legendgroup: hw, showlegend: i === 0,
        hovertemplate: LABEL[hw] + ' · %{x}워커<br>' + hoverFmt + '<extra></extra>' }));
      const lx = s.x[s.x.length - 1], ly = s.y[s.y.length - 1];
      ends.push(endLabel(xa, ya, lx, ly, labelOf(ly)));
    });
    const m = markerShapes(xa);
    shapes.push(...m.shapes, ...smtShape(xa));
    notes.push(...m.notes, panelLabel(xa, 'affinity ' + mode.toUpperCase()));
  });
  const top = ymax * 1.08;
  Plotly.newPlot(id, traces, baseLayout({
    title: title(ttl),
    margin: { l: 64, r: 48, t: 92, b: 56 },
    xaxis: axis({ domain: [0, 0.47], tickvals: TICKS, title: { text: '워커 수' }, range: [0, XMAX + 3] }),
    xaxis2: axis({ domain: [0.53, 1], tickvals: TICKS, title: { text: '워커 수' }, range: [0, XMAX + 3] }),
    yaxis: axis({ title: { text: yTitle }, range: [0, top] }),
    yaxis2: axis({ anchor: 'x2', matches: 'y', range: [0, top] }),
    shapes: shapes, annotations: dedupeLabels(ends, top).concat(notes), hovermode: 'closest',
  }), CONFIG);
}
scalingPanels('chart-speedup', 'Per-core 확장률 — 1워커 처리량 대비 배수', '확장률 (×)',
  speedups, v => v.toFixed(1) + '×', '%{y:.2f}×', true);
scalingPanels('chart-throughput', 'Per-core 처리량 — 워커 수별', '처리량 (M msg/s)',
  s => { const p = pts(s); return { x: p.x, y: p.y.map(v => v / 1e6) }; },
  v => v.toFixed(1) + 'M', '%{y:.2f}M msg/s', false);

// ── 확장 한계 분해 (target 전용, small multiples: affinity OFF | ON) ──
(function () {
  if (!D.diag) return;
  const SERIES = [
    ['parallel', '메시지마다 post', COLOR.shared],
    ['batch64', '64개 묶음', COLOR.lockfree],
    ['batch', '1,024개 묶음', COLOR.target],
    ['compute', '연산만 (asio 없음)', COLOR.percore],
  ];
  const traces = [], ends = [], shapes = [], notes = [];
  [['off', 'x', 'y'], ['on', 'x2', 'y2']].forEach(([mode, xa, ya], i) => {
    traces.push({ type: 'scatter', mode: 'lines', name: '이상적 선형 (배수 = 워커 수)', x: [1, XMAX], y: [1, XMAX],
      xaxis: xa, yaxis: ya, line: { color: REF, width: 1.5, dash: 'dash' }, hoverinfo: 'skip',
      legendgroup: 'ideal', showlegend: i === 0 });
    const b = D.batch ? D.batch[mode] : {};
    const src = { parallel: D.diag[mode].parallel, batch64: b.percore64 || {}, batch: b.percore || {},
      compute: D.diag[mode].compute };
    SERIES.forEach(([k, name, color]) => {
      const s = speedups(src[k] || {});
      if (!s.x.length) return;
      traces.push(line(name, color, s.x, s.y, {
        xaxis: xa, yaxis: ya, legendgroup: k, showlegend: i === 0,
        hovertemplate: name + ' · %{x}워커<br>%{y:.2f}×<extra></extra>' }));
      const ly = s.y[s.y.length - 1];
      ends.push(endLabel(xa, ya, s.x[s.x.length - 1], ly, ly.toFixed(1) + '×'));
    });
    const m = markerShapes(xa, D.target.markers);
    shapes.push(...m.shapes, ...smtShape(xa));
    notes.push(...m.notes, panelLabel(xa, 'affinity ' + mode.toUpperCase()));
  });
  const top = XMAX * 1.08;
  Plotly.newPlot('chart-diag', traces, baseLayout({
    title: title(LABEL.target + ' · Per-core 확장률 — 측정 범위별'),
    margin: { l: 64, r: 48, t: 92, b: 56 },
    xaxis: axis({ domain: [0, 0.47], tickvals: TICKS, title: { text: '워커 수' }, range: [0, XMAX + 3] }),
    xaxis2: axis({ domain: [0.53, 1], tickvals: TICKS, title: { text: '워커 수' }, range: [0, XMAX + 3] }),
    yaxis: axis({ title: { text: '확장률 (×)' }, range: [0, top] }),
    yaxis2: axis({ anchor: 'x2', matches: 'y', range: [0, top] }),
    shapes: shapes, annotations: dedupeLabels(ends, top).concat(notes), hovermode: 'closest',
  }), CONFIG);
})();

// ── 배치 워크로드: 아키텍처별 처리량 (target 전용, small multiples: affinity OFF | ON) ──
(function () {
  if (!D.batch) return;
  const traces = [], ends = [], shapes = [], notes = [];
  let ymax = 0;
  [['off', 'x', 'y'], ['on', 'x2', 'y2']].forEach(([mode, xa, ya], i) => {
    ['percore', 'shared', 'lockfree'].forEach(k => {
      const p = pts(D.batch[mode][k]);
      if (!p.x.length) return;
      const y = p.y.map(v => v / 1e6);
      ymax = Math.max(ymax, ...y);
      traces.push(line(ARCH_NAME[k], COLOR[k], p.x, y, {
        xaxis: xa, yaxis: ya, legendgroup: k, showlegend: i === 0,
        hovertemplate: ARCH_NAME[k] + ' · %{x}워커<br>%{y:.0f}M msg/s<extra></extra>' }));
      ends.push(endLabel(xa, ya, p.x[p.x.length - 1], y[y.length - 1], y[y.length - 1].toFixed(0) + 'M'));
    });
    const m = markerShapes(xa, D.target.markers);
    shapes.push(...m.shapes, ...smtShape(xa));
    notes.push(...m.notes, panelLabel(xa, 'affinity ' + mode.toUpperCase()));
  });
  const top = ymax * 1.08;
  Plotly.newPlot('chart-batch', traces, baseLayout({
    title: title(LABEL.target + ' · 아키텍처별 처리량 — post당 메시지 1,024개'),
    margin: { l: 64, r: 48, t: 92, b: 56 },
    xaxis: axis({ domain: [0, 0.47], tickvals: TICKS, title: { text: '워커 수' }, range: [0, XMAX + 3] }),
    xaxis2: axis({ domain: [0.53, 1], tickvals: TICKS, title: { text: '워커 수' }, range: [0, XMAX + 3] }),
    yaxis: axis({ title: { text: '처리량 (M msg/s)' }, range: [0, top] }),
    yaxis2: axis({ anchor: 'x2', matches: 'y', range: [0, top] }),
    shapes: shapes, annotations: dedupeLabels(ends, top).concat(notes), hovermode: 'closest',
  }), CONFIG);
})();

// ── 3. 아키텍처 비교 (target, affinity ON) ──
(function () {
  const fam = D.scaling.target.on;
  const traces = [], ends = [];
  let ymax = 0;
  ['percore', 'shared', 'lockfree'].forEach(k => {
    const p = pts(fam[k]);
    if (!p.x.length) return;
    const y = p.y.map(v => v / 1e6);
    ymax = Math.max(ymax, ...y);
    traces.push(line(ARCH_NAME[k], COLOR[k], p.x, y, {
      hovertemplate: ARCH_NAME[k] + ' · %{y:.2f}M msg/s<extra></extra>' }));
    ends.push(endLabel('x', 'y', p.x[p.x.length - 1], y[y.length - 1], y[y.length - 1].toFixed(1) + 'M'));
  });
  const m = markerShapes('x');
  Plotly.newPlot('chart-arch', traces, baseLayout({
    title: title(LABEL.target + ' · affinity ON — 아키텍처별 처리량'),
    margin: { l: 64, r: 56, t: 92, b: 56 },
    xaxis: axis({ tickvals: TICKS, title: { text: '워커 수' }, range: [0, XMAX + 3] }),
    yaxis: axis({ title: { text: '처리량 (M msg/s)' }, range: [0, ymax * 1.08] }),
    shapes: m.shapes.concat(smtShape('x')),
    annotations: dedupeLabels(ends, ymax * 1.08).concat(m.notes),
    hovermode: 'x unified',
  }), CONFIG);
})();

// ── 4. Affinity ON 변화율 (워커 수별, CPU별) ──
(function () {
  const traces = [];
  ['target', 'reference'].forEach(hw => {
    const off = D.scaling[hw].off.percore, on = D.scaling[hw].on.percore;
    const xs = Object.keys(on).map(Number).filter(n => off[n]).sort((a, b) => a - b);
    traces.push({ type: 'bar', name: LABEL[hw], x: xs.map(String), y: xs.map(n => (on[n] / off[n] - 1) * 100),
      marker: { color: COLOR[hw], cornerradius: 4 },
      hovertemplate: LABEL[hw] + ' · %{x}워커<br>%{y:+.1f}%<extra></extra>' });
  });
  const cats = TICKS.map(String);
  Plotly.newPlot('chart-affinity', traces, baseLayout({
    title: title('Per-core 처리량 — affinity ON 변화율 (OFF 대비)'),
    barmode: 'group', bargap: 0.35, bargroupgap: 0.12,
    xaxis: axis({ type: 'category', categoryorder: 'array', categoryarray: cats, title: { text: '워커 수' } }),
    yaxis: axis({ title: { text: '변화율 (%)' }, zeroline: true, zerolinecolor: 'rgba(255,255,255,0.35)', ticksuffix: '%' }),
    hovermode: 'closest',
  }), CONFIG);
})();

// ── 5/6. 코어 간 통신 ──
function crossChart(id, key, scale, unit, ttl, digits) {
  const traces = ['target', 'reference'].map(hw => ({
    type: 'bar', name: LABEL[hw], x: ['affinity OFF', 'affinity ON'],
    y: ['off', 'on'].map(m => D.cross[hw][m][key] == null ? null : D.cross[hw][m][key] / scale),
    marker: { color: COLOR[hw], cornerradius: 4 },
    text: ['off', 'on'].map(m => D.cross[hw][m][key] == null ? '' : (D.cross[hw][m][key] / scale).toFixed(digits)),
    textposition: 'outside', textfont: { color: INK, size: 11 }, cliponaxis: false,
    hovertemplate: LABEL[hw] + ' · %{x}<br>%{y:.' + digits + 'f} ' + unit + '<extra></extra>' }));
  Plotly.newPlot(id, traces, baseLayout({
    title: title(ttl), barmode: 'group', bargap: 0.45, bargroupgap: 0.12,
    xaxis: axis({}), yaxis: axis({ title: { text: unit }, rangemode: 'tozero' }),
    margin: { l: 60, r: 20, t: 80, b: 40 },
  }), CONFIG);
}
crossChart('chart-rtt', 'rtt_ns', 1000, 'µs', '왕복 지연 (RTT) — 낮을수록 좋음', 2);
crossChart('chart-post', 'post_ips', 1e6, 'M msg/s', 'Post 처리량 — 높을수록 좋음', 2);

// ── 7. 컴포넌트 속도 배수 ──
(function () {
  const g = D.components.slice().sort((a, b) => a.ratio - b.ratio);
  const colors = g.map(r => r.ratio >= 1 ? COLOR.target : COLOR.reference);
  const lo = Math.min(0.5, ...g.map(r => r.ratio)) * 0.9, hi = Math.max(2, ...g.map(r => r.ratio)) * 1.15;
  // 막대는 1×에서 시작 (base=1, 길이=배수-1) — 로그 축에서 좌우 대칭
  Plotly.newPlot('chart-components', [{
    type: 'bar', orientation: 'h', y: g.map(r => r.component), x: g.map(r => r.ratio - 1), base: 1,
    marker: { color: colors, cornerradius: 4 },
    text: g.map(r => r.ratio.toFixed(2) + '×'), textposition: 'outside', textfont: { color: INK, size: 11 },
    cliponaxis: false,
    customdata: g.map(r => [r.ratio, r.n]),
    hovertemplate: '%{y}<br>%{customdata[0]:.2f}× (%{customdata[1]}개 측정 기하평균)<extra></extra>',
    showlegend: false,
  }], baseLayout({
    title: title(LABEL.target + ' 속도 배수 (' + LABEL.reference + ' = 1×)'),
    margin: { l: 190, r: 60, t: 56, b: 48 }, bargap: 0.4,
    xaxis: axis({ type: 'log', range: [Math.log10(lo), Math.log10(hi)], tickvals: [0.5, 0.75, 1, 1.5, 2, 3, 4],
      ticktext: ['0.5×', '0.75×', '1×', '1.5×', '2×', '3×', '4×'], title: { text: '속도 배수 (로그 축)' } }),
    yaxis: axis({ automargin: true, tickfont: { color: INK, size: 12 } }),
    shapes: [{ type: 'line', xref: 'x', yref: 'paper', x0: 1, x1: 1, y0: 0, y1: 1,
      line: { color: 'rgba(255,255,255,0.4)', width: 1 } }],
  }), CONFIG);
})();

// ── 사이드바 활성 표시 ──
(function () {
  const items = document.querySelectorAll('.nav-item');
  const obs = new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return;
    items.forEach(i => i.classList.toggle('active', i.getAttribute('href') === '#' + e.target.id));
  }), { rootMargin: '-80px 0px -60% 0px' });
  document.querySelectorAll('section[id]').forEach(s => obs.observe(s));
})();
'''


def main():
    ap = argparse.ArgumentParser(description='Apex Core hardware comparison report (HTML)')
    ap.add_argument('--data-dir', required=True, help='Benchmark data root (docs/apex_core/benchmark)')
    ap.add_argument('--version', required=True, help='Version directory (e.g. v0.6.5.0)')
    ap.add_argument('--target', required=True, help='Target hardware directory (e.g. R9-9950X-16C32T)')
    ap.add_argument('--reference', required=True, help='Reference hardware directory (e.g. i7-14700-20C28T)')
    ap.add_argument('--target-label', default=None, help='Display name (default: metadata short_name or dir)')
    ap.add_argument('--reference-label', default=None, help='Display name (default: metadata short_name or dir)')
    ap.add_argument('--analysis', default=None, help='Analysis JSON (summary/method/scaling/... keys)')
    ap.add_argument('--output', required=True, help='Output HTML path')
    args = ap.parse_args()

    tgt_b, tgt_m = load_hardware(args.data_dir, args.version, args.target)
    ref_b, ref_m = load_hardware(args.data_dir, args.version, args.reference)
    an = {}
    if args.analysis:
        with open(args.analysis, encoding='utf-8') as f:
            an = json.load(f)

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    page = build(tgt_b, tgt_m, ref_b, ref_m, an, args.version,
                 (args.target_label, args.reference_label, args.target, args.reference))
    out.write_text(page, encoding='utf-8')
    print(f'Report generated: {out}')


if __name__ == '__main__':
    main()
