#!/usr/bin/env python3
# Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.
"""README 대문 차트 — 아키텍처별 처리량 (post당 메시지 1,024개, affinity ON).

하드웨어 비교 보고서의 '배치 워크로드' 차트와 같은 데이터·색으로 정적 PNG를 그린다.

    python generate_readme_chart.py \
        --data docs/apex_core/benchmark/v0.6.5.0/R9-9950X-16C32T/data \
        --output docs/apex_core/benchmark/architecture_scaling.png \
        --output docs/gh-pages/benchmark/images/architecture_scaling.png
"""

import argparse
import json
import re
from pathlib import Path

import matplotlib

matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

# generate_hardware_comparison.py 차트와 같은 색
SURFACE = '#1E293B'
INK = '#F1F5F9'
INK2 = '#94A3B8'
GRID = (1, 1, 1, 0.08)
REF = '#64748B'

# (벤치마크, 범례, 색, 선, 마커)
SERIES = [
    ('BM_PerCore_Batched', 'Per-core (Apex)', '#00a888', '-', 'o'),
    ('BM_Shared_Batched', 'Shared (64-shard)', '#d28e05', '--', 's'),
    ('BM_Shared_LockFree_Batched', 'Shared (lock-free)', '#9887ef', ':', 'D'),
]

# 직접 표시할 값: 벤치마크 → {워커 수: (오프셋 pt, ha, va)}. 선·눈금과 겹치지 않는 자리로 고정
LABELS = {
    'BM_PerCore_Batched': {
        1: ((0, 12), 'center', 'bottom'),
        8: ((10, -4), 'left', 'top'),
        16: ((10, 8), 'left', 'bottom'),
        32: ((0, 12), 'center', 'bottom'),
    },
    'BM_Shared_Batched': {32: ((10, 0), 'left', 'center')},
    'BM_Shared_LockFree_Batched': {32: ((10, 0), 'left', 'center')},
}


def load_series(path):
    """Google Benchmark JSON → {벤치마크: {워커 수: items/s}}. 반복 측정이면 중앙값만 쓴다."""
    benchmarks = json.loads(path.read_text(encoding='utf-8'))['benchmarks']
    medians = [b for b in benchmarks if b.get('run_type') == 'aggregate' and b.get('aggregate_name') == 'median']
    out = {}
    for b in medians or benchmarks:
        m = re.match(r'^(BM_\w+?)/(\d+)', b.get('run_name', b['name']))
        if m:
            out.setdefault(m.group(1), {})[int(m.group(2))] = b['items_per_second']
    return out


def pick_font():
    names = {f.name for f in font_manager.fontManager.ttflist}
    for name in ('Malgun Gothic', 'Noto Sans CJK KR', 'Noto Sans KR', 'NanumGothic', 'AppleGothic'):
        if name in names:
            return name
    return 'DejaVu Sans'


def fmt_m(v):
    return f'{v / 1e6:,.0f}M'


def draw(series, meta, outputs):
    plt.rcParams['font.family'] = pick_font()
    plt.rcParams['axes.unicode_minus'] = False

    phys = meta['physical_cores']
    percore = series['BM_PerCore_Batched']
    base = percore[1]
    workers = sorted(percore)
    x_right = workers[-1] + 4  # 끝 값 표시 자리

    fig, ax = plt.subplots(figsize=(12, 6.4), dpi=180)
    fig.patch.set_facecolor(SURFACE)
    ax.set_facecolor(SURFACE)
    fig.subplots_adjust(left=0.075, right=0.975, top=0.83, bottom=0.11)

    y_top = base * phys / 1e6 * 1.12

    # 물리 코어 경계와 SMT 구간
    ax.axvspan(phys, x_right, color=(1, 1, 1, 0.035), lw=0, zorder=0)
    ax.axvline(phys, color=REF, lw=1, ls=(0, (2, 3)), zorder=1)
    ax.text(phys + 0.4, y_top * 0.985, f'물리 코어 {phys}개', color=INK2, fontsize=10, va='top')
    ax.text(x_right - 0.4, y_top * 0.985, 'SMT 구간', color=INK2, fontsize=10, va='top', ha='right')

    # 이상적 선형 (1워커 × N, 물리 코어까지)
    ax.plot([1, phys], [base / 1e6, base * phys / 1e6], color=REF, lw=1.3, ls='--', zorder=2,
            label='이상적 선형 (1워커 × N)')

    for key, label, color, ls, marker in SERIES:
        s = series[key]
        xs = sorted(s)
        ax.plot(xs, [s[x] / 1e6 for x in xs], color=color, lw=2.2, ls=ls, marker=marker, ms=6.5,
                markeredgecolor=SURFACE, markeredgewidth=1.5, label=label, zorder=3)
        is_percore = key == 'BM_PerCore_Batched'
        for n, (offset, ha, va) in LABELS[key].items():
            v = s[n]
            text = fmt_m(v)
            if is_percore and n > 1:
                text += f' ({v / base:.1f}×)'
            ax.annotate(text, (n, v / 1e6), textcoords='offset points', xytext=offset, ha=ha, va=va,
                        color=INK, fontsize=10, fontweight='bold' if is_percore else 'normal', zorder=4)

    ax.set_xlim(0, x_right)
    ax.set_ylim(0, y_top)
    ax.set_xticks(workers)
    ax.set_xlabel('워커 수', color=INK2, fontsize=11, labelpad=8)
    ax.set_ylabel('처리량 (M msg/s)', color=INK2, fontsize=11, labelpad=8)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: f'{v:,.0f}'))
    ax.tick_params(colors=INK2, labelsize=10, length=0)
    ax.grid(axis='y', color=GRID, lw=1)
    for side in ('top', 'right', 'left'):
        ax.spines[side].set_visible(False)
    ax.spines['bottom'].set_color((1, 1, 1, 0.15))

    legend = ax.legend(loc='upper left', frameon=True, fontsize=10.5, borderpad=0.8, labelspacing=0.6)
    legend.get_frame().set_facecolor('#0F172A')
    legend.get_frame().set_edgecolor((1, 1, 1, 0.12))
    for t in legend.get_texts():
        t.set_color(INK)

    fig.text(0.075, 0.94, f'{meta["short_name"]} · 아키텍처별 처리량 — post당 메시지 1,024개', color=INK,
             fontsize=15, fontweight='bold')
    fig.text(0.075, 0.885, f'균일 {phys}코어 · 워커를 물리 코어에 고정(affinity ON) · 5회 반복 중앙값',
             color=INK2, fontsize=11)

    for out in outputs:
        out.parent.mkdir(parents=True, exist_ok=True)
        fig.savefig(out, facecolor=SURFACE)
        print(f'wrote {out}')


def main():
    ap = argparse.ArgumentParser(description='README 대문 차트 생성')
    ap.add_argument('--data', required=True, type=Path,
                    help='architecture_comparison_affinity.json과 metadata.json이 있는 디렉토리')
    ap.add_argument('--output', required=True, type=Path, action='append', help='PNG 경로 (여러 번 지정 가능)')
    args = ap.parse_args()

    meta = json.loads((args.data / 'metadata.json').read_text(encoding='utf-8'))
    series = load_series(args.data / 'architecture_comparison_affinity.json')
    draw(series, meta, args.output)


if __name__ == '__main__':
    main()
