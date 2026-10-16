# Selectable libraries for scans and CRC verification

## Objective

Make DataSentinel operations select configured filesystem backup relations (libraries) by their user-defined relation name. Do not use source/destination paths as the user-facing identifier, and do not limit the workflow to fixed categories such as Photos, Videos, or Both.

## Current architectural constraints

The current application already stores named filesystem relations in `filesystem_backup_relations` (`id`, `name`, `source_path`, `destination_path`, `enabled`). The scan engine still has fixed roots for photos and videos, while backup verification reads the global backup manifest and uses the global `backup_destination_dir`. The new feature must make the selected relation IDs flow through the API, execution engine, history/events, and scheduler.

## Functional requirements

### 1. Relation selector

- Populate a multi-select control from enabled configured relations.
- Display the relation's configured `name` as the label; never expose raw paths as the selection label.
- Use stable relation IDs as API/storage values, not names or paths.
- Show a useful empty state when no enabled relations are configured.
- Validate submitted IDs against currently enabled relations; reject unknown/disabled IDs instead of silently scanning everything.

### 2. Manual scans

- Allow the user to select any subset of configured libraries: one, several, or all.
- Remove the fixed Photos / Videos / Both choice from this workflow.
- The selected relations must define the source roots and destination mappings used by the scan.
- Keep each file's relation identity available for event details and results, so an issue can be traced back to the configured relation name.
- Preserve existing cancellation, progress reporting, and safe path-boundary checks.

### 3. Scheduled scans

- Each scan schedule stores its own selected relation IDs.
- The scheduler must pass that selection to the scan engine at execution time.
- Editing one schedule must not alter the selection of another schedule.
- Define explicit migration/default behavior for existing schedules; never silently broaden an existing schedule to all libraries.

### 4. Manual and scheduled CRC verification

- Apply the same multi-select control to manual CRC verification and its schedule.
- Verify only manifest entries belonging to the selected relations, using each relation's source/destination mapping.
- Persist selected relation IDs independently for each CRC schedule.
- If a selected relation has no manifest entries, report that clearly rather than implying the whole system was checked.
- Keep CRC verification read-only and preserve missing-file, mismatch, and error reporting.

### 5. HMI and traceability

- Use the same relation-name selector component for manual scans, scan schedules, manual CRC checks, and CRC schedules.
- Show the selected relation names in the operation status/history where feasible.
- Keep selection and execution results understandable in both Spanish and English.
- Do not use directory paths as the primary identifier in controls, logs, or event summaries.

## Acceptance criteria

1. A user can select one, two, or many enabled relations for a manual scan.
2. A scan never processes unselected relations.
3. Two schedules can select different relation sets and retain them after restart.
4. Manual CRC verification can target a subset of relations.
5. Two CRC schedules can select different relation sets and retain them after restart.
6. The UI displays relation names, while requests persist stable relation IDs.
7. Events and results identify the relation responsible for an issue.
8. Existing databases are migrated safely, and old installations do not unexpectedly switch to scanning every relation.
9. Tests cover empty selection, invalid/disabled IDs, multiple selections, independent schedules, relation-specific manifest filtering, and cancellation.
10. Existing backup relation management and unrelated HMI features continue to work.

## Implementation note

This is a cross-cutting change, not only a selector in the template. The scan engine, manifest/history model, scheduling configuration, API validation, and HMI must all agree on the selected relation IDs before the feature can be considered complete.
