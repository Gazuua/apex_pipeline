// Copyright (c) 2026 Gazuua. All rights reserved. Licensed under the MIT License.

package backlog

import (
	"context"
	"testing"

	"github.com/Gazuua/apex_pipeline/apex_tools/apex-agent/internal/store"
)

func TestParseBacklogMD_Basic(t *testing.T) {
	content := `# BACKLOG

다음 발번: 5

---

## NOW

### #1. First issue
- **등급**: CRITICAL
- **스코프**: core
- **타입**: bug
- **설명**: Something broken

### #2. Second issue
- **등급**: MAJOR
- **스코프**: shared, tools
- **타입**: design-debt
- **연관**: #1
- **설명**: Needs refactoring

---

## IN VIEW

### #3. Future work
- **등급**: MINOR
- **스코프**: docs
- **타입**: docs
- **설명**: Write docs

---

## DEFERRED
`

	items, err := ParseBacklogMD(content)
	if err != nil {
		t.Fatal(err)
	}

	if len(items) != 3 {
		t.Fatalf("got %d items, want 3", len(items))
	}

	// Item 1 — scope/type normalized to UPPER_SNAKE_CASE
	if items[0].ID != 1 || items[0].Severity != "CRITICAL" || items[0].Timeframe != "NOW" {
		t.Errorf("item 1: %+v", items[0])
	}
	if items[0].Scope != "CORE" {
		t.Errorf("item 1 scope = %q, want CORE", items[0].Scope)
	}
	if items[0].Type != "BUG" {
		t.Errorf("item 1 type = %q, want BUG", items[0].Type)
	}
	if items[0].Position != 1 {
		t.Errorf("item 1 position = %d, want 1", items[0].Position)
	}

	// Item 2 — multi-scope normalized
	if items[1].ID != 2 || items[1].Related != "1" || items[1].Timeframe != "NOW" {
		t.Errorf("item 2: %+v", items[1])
	}
	if items[1].Scope != "SHARED, TOOLS" {
		t.Errorf("item 2 scope = %q, want 'SHARED, TOOLS'", items[1].Scope)
	}
	if items[1].Type != "DESIGN_DEBT" {
		t.Errorf("item 2 type = %q, want DESIGN_DEBT", items[1].Type)
	}
	if items[1].Position != 2 {
		t.Errorf("item 2 position = %d, want 2", items[1].Position)
	}

	// Item 3
	if items[2].ID != 3 || items[2].Timeframe != "IN_VIEW" {
		t.Errorf("item 3: %+v", items[2])
	}
	if items[2].Position != 1 {
		t.Errorf("item 3 position = %d, want 1 (first in IN_VIEW)", items[2].Position)
	}
}

func TestParseBacklogHistoryMD_Basic(t *testing.T) {
	content := `# BACKLOG HISTORY

<!-- NEW_ENTRY_BELOW -->

### #128. AuthService locked_until fix
- **등급**: MAJOR | **스코프**: auth-svc | **타입**: bug
- **해결**: 2026-03-22 11:00:06 | **방식**: FIXED | **커밋**: 0c088c9
- **비고**: Time comparison added

### #39. CMakeLists hardcoded paths
- **등급**: MINOR | **스코프**: infra | **타입**: infra
- **해결**: 2026-03-22 11:00:06 | **방식**: FIXED
- **비고**: APEX_CORE_BIN_DIR variable
`

	items, err := ParseBacklogHistoryMD(content)
	if err != nil {
		t.Fatal(err)
	}

	if len(items) != 2 {
		t.Fatalf("got %d items, want 2", len(items))
	}

	if items[0].ID != 128 || items[0].Status != StatusResolved || items[0].Resolution != "FIXED" {
		t.Errorf("item 128: %+v", items[0])
	}
	if items[0].Severity != "MAJOR" || items[0].Scope != "AUTH_SVC" {
		t.Errorf("item 128 fields: severity=%q scope=%q", items[0].Severity, items[0].Scope)
	}
	if items[0].Type != "BUG" {
		t.Errorf("item 128 type = %q, want BUG", items[0].Type)
	}
}

func TestParseBacklogMD_RelatedFormatting(t *testing.T) {
	content := `## NOW

### #10. Multi related
- **등급**: MAJOR
- **스코프**: core
- **타입**: bug
- **연관**: #24, #29, #132
- **설명**: Has many related
`

	items, _ := ParseBacklogMD(content)
	if len(items) != 1 {
		t.Fatal("expected 1 item")
	}
	if items[0].Related != "24,29,132" {
		t.Errorf("related = %q, want '24,29,132'", items[0].Related)
	}
}

func TestImportItems_Basic(t *testing.T) {
	s, err := store.Open(":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()

	mig := store.NewMigrator(s)
	mod := New(s)
	mod.RegisterSchema(mig)
	if err := mig.Migrate(); err != nil {
		t.Fatalf("migrate: %v", err)
	}

	items := []BacklogItem{
		{ID: 1, Title: "Bug", Severity: "CRITICAL", Timeframe: "NOW", Scope: "CORE", Type: "BUG", Description: "Fix it", Position: 1, Status: "OPEN"},
		{ID: 2, Title: "Done", Severity: "MINOR", Timeframe: "NOW", Scope: "DOCS", Type: "DOCS", Description: "Was done", Position: 2, Status: StatusResolved, Resolution: "FIXED"},
	}

	count, err := mod.manager.ImportItems(context.Background(),items)
	if err != nil {
		t.Fatal(err)
	}
	if count != 2 {
		t.Errorf("imported %d, want 2", count)
	}

	// Verify open item
	item, err := mod.manager.Get(context.Background(),1)
	if err != nil {
		t.Fatalf("Get item 1: %v", err)
	}
	if item.Status != "OPEN" {
		t.Errorf("item 1 status = %q, want 'OPEN'", item.Status)
	}

	// Verify resolved item
	item2, err := mod.manager.Get(context.Background(),2)
	if err != nil {
		t.Fatalf("Get item 2: %v", err)
	}
	if item2.Status != "RESOLVED" {
		t.Errorf("item 2 status = %q, want 'RESOLVED'", item2.Status)
	}
}

// A fresh DB (new machine) must restore RESOLVED history items with legacy values
// (no timeframe, retired scope). Before the fix the first such item aborted the
// import, so merges were blocked and the DB kept only the items imported before it.
func TestImportItems_ResolvedHistoryLegacyValues(t *testing.T) {
	s, err := store.Open(":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()

	mig := store.NewMigrator(s)
	mod := New(s)
	mod.RegisterSchema(mig)
	if err := mig.Migrate(); err != nil {
		t.Fatalf("migrate: %v", err)
	}

	items := []BacklogItem{
		{ID: 1, Title: "Old done", Severity: "MINOR", Timeframe: "", Scope: "CI, E2E", Type: "DOCS", Description: "history", Status: StatusResolved, Resolution: "FIXED"},
		{ID: 2, Title: "Next", Severity: "MAJOR", Timeframe: "NOW", Scope: "CORE", Type: "BUG", Description: "open", Status: "OPEN"},
	}
	count, err := mod.manager.ImportItems(context.Background(), items)
	if err != nil {
		t.Fatalf("ImportItems: %v", err)
	}
	if count != 2 {
		t.Errorf("imported %d, want 2", count)
	}
	item, err := mod.manager.Get(context.Background(), 1)
	if err != nil {
		t.Fatalf("Get item 1: %v", err)
	}
	if item.Timeframe != "" || item.Scope != "CI, E2E" || item.Status != StatusResolved {
		t.Errorf("item 1 = (timeframe %q, scope %q, status %q), want the file's", item.Timeframe, item.Scope, item.Status)
	}

	// OPEN items are still validated, from import or CLI.
	open := []BacklogItem{
		{ID: 3, Title: "No timeframe", Severity: "MINOR", Timeframe: "", Scope: "DOCS", Type: "DOCS", Description: "x", Status: "OPEN"},
		{ID: 4, Title: "Retired scope", Severity: "MINOR", Timeframe: "NOW", Scope: "E2E", Type: "DOCS", Description: "x", Status: "OPEN"},
	}
	for _, it := range open {
		if _, err := mod.manager.ImportItems(context.Background(), []BacklogItem{it}); err == nil {
			t.Errorf("ImportItems accepted OPEN item %q", it.Title)
		}
	}
	if err := mod.manager.Add(context.Background(), &BacklogItem{Title: "cli", Severity: "MINOR", Scope: "DOCS", Type: "DOCS", Status: StatusResolved}); err == nil {
		t.Error("Add accepted an item without timeframe")
	}
}

// A new item keeps the file's created_at/updated_at; CLI add ignores them.
func TestImportItems_KeepsFileTimestamps(t *testing.T) {
	s, mgr := setupExportTestDB(t)
	defer s.Close()
	ctx := context.Background()

	items := []BacklogItem{{ID: 7, Title: "t", Severity: "MINOR", Timeframe: "NOW", Scope: "DOCS", Type: "DOCS",
		Description: "d", Status: "OPEN", CreatedAt: "2026-03-01 09:00:00", UpdatedAt: "2026-03-02 10:00:00"}}
	if _, err := mgr.ImportItems(ctx, items); err != nil {
		t.Fatalf("ImportItems: %v", err)
	}
	got, err := mgr.Get(ctx, 7)
	if err != nil {
		t.Fatalf("Get: %v", err)
	}
	if got.CreatedAt != "2026-03-01 09:00:00" || got.UpdatedAt != "2026-03-02 10:00:00" {
		t.Errorf("timestamps = (%q, %q), want the file's", got.CreatedAt, got.UpdatedAt)
	}

	cli := &BacklogItem{Title: "cli", Severity: "MINOR", Timeframe: "NOW", Scope: "DOCS", Type: "DOCS",
		Description: "d", CreatedAt: "2000-01-01 00:00:00"}
	if err := mgr.Add(ctx, cli); err != nil {
		t.Fatalf("Add: %v", err)
	}
	got, _ = mgr.Get(ctx, cli.ID)
	if got.CreatedAt == "2000-01-01 00:00:00" {
		t.Error("Add took created_at from the caller")
	}
}

// Rows an older import inserted with the import time get the file's timestamps
// back: created_at always, updated_at only while the row still matches the file.
func TestImportItems_RestoresLostTimestamps(t *testing.T) {
	s, mgr := setupExportTestDB(t)
	defer s.Close()
	ctx := context.Background()

	// Exported files always carry positions (Add assigns them from 1).
	same := BacklogItem{ID: 1, Title: "same", Severity: "MINOR", Timeframe: "NOW", Scope: "DOCS", Type: "DOCS", Description: "d", Position: 1, Status: "OPEN"}
	edited := BacklogItem{ID: 2, Title: "edited", Severity: "MINOR", Timeframe: "NOW", Scope: "DOCS", Type: "DOCS", Description: "local", Position: 2, Status: "OPEN"}
	// Lossy restore: no timestamps → now.
	if _, err := mgr.ImportItems(ctx, []BacklogItem{same, edited}); err != nil {
		t.Fatalf("ImportItems (lossy): %v", err)
	}
	before, _ := mgr.Get(ctx, 2)

	same.CreatedAt, same.UpdatedAt = "2026-03-01 09:00:00", "2026-03-02 10:00:00"
	edited.CreatedAt, edited.UpdatedAt = "2026-03-01 09:00:00", "2026-03-02 10:00:00"
	edited.Description = "file"
	if _, err := mgr.ImportItems(ctx, []BacklogItem{same, edited}); err != nil {
		t.Fatalf("ImportItems (file): %v", err)
	}

	got, _ := mgr.Get(ctx, 1)
	if got.CreatedAt != same.CreatedAt || got.UpdatedAt != same.UpdatedAt {
		t.Errorf("#1 timestamps = (%q, %q), want the file's", got.CreatedAt, got.UpdatedAt)
	}
	got, _ = mgr.Get(ctx, 2)
	if got.CreatedAt != edited.CreatedAt {
		t.Errorf("#2 created_at = %q, want the file's", got.CreatedAt)
	}
	if got.UpdatedAt != before.UpdatedAt || got.Description != "local" {
		t.Errorf("#2 = (updated_at %q, description %q), want the local row kept (%q, \"local\")",
			got.UpdatedAt, got.Description, before.UpdatedAt)
	}
}

func TestImportItems_SkipDuplicates(t *testing.T) {
	s, err := store.Open(":memory:")
	if err != nil {
		t.Fatal(err)
	}
	defer s.Close()

	mig := store.NewMigrator(s)
	mod := New(s)
	mod.RegisterSchema(mig)
	if err := mig.Migrate(); err != nil {
		t.Fatalf("migrate: %v", err)
	}

	items := []BacklogItem{
		{ID: 1, Title: "Bug", Severity: "CRITICAL", Timeframe: "NOW", Scope: "CORE", Type: "BUG", Description: "Fix", Position: 1, Status: "OPEN"},
	}

	if _, err := mod.manager.ImportItems(context.Background(),items); err != nil {
		t.Fatalf("first ImportItems: %v", err)
	}
	count, _ := mod.manager.ImportItems(context.Background(),items) // second import — updates existing
	if count != 1 {
		t.Errorf("duplicate import count = %d, want 1 (update)", count)
	}

	// Verify metadata is preserved after re-import.
	got, _ := mod.manager.Get(context.Background(),1)
	if got.Severity != "CRITICAL" || got.Timeframe != "NOW" {
		t.Errorf("re-imported item mismatch: severity=%s, timeframe=%s", got.Severity, got.Timeframe)
	}

	// Verify FIXING status is preserved on re-import.
	mod.manager.SetStatus(context.Background(),1, "FIXING")
	items[0].Timeframe = "IN_VIEW" // MD에서 timeframe 변경
	count, _ = mod.manager.ImportItems(context.Background(),items)
	if count != 1 {
		t.Errorf("update count = %d, want 1", count)
	}
	got, _ = mod.manager.Get(context.Background(),1)
	if got.Status != "FIXING" {
		t.Errorf("FIXING status should be preserved, got %s", got.Status)
	}
	if got.Timeframe != "IN_VIEW" {
		t.Errorf("timeframe should be updated to IN_VIEW, got %s", got.Timeframe)
	}

	// Verify RESOLVED status is also preserved — DB owns status, import never touches it.
	mod.manager.Resolve(context.Background(),1, "FIXED")
	items[0].Status = "OPEN" // MD says OPEN, but DB says RESOLVED
	count, _ = mod.manager.ImportItems(context.Background(),items)
	if count != 1 {
		t.Errorf("update count = %d, want 1", count)
	}
	got, _ = mod.manager.Get(context.Background(),1)
	if got.Status != "RESOLVED" {
		t.Errorf("RESOLVED status should be preserved, got %s", got.Status)
	}
}
