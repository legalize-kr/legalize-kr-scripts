# admrules

Administrative rules pipeline package for `target=admrul`.

Scope:

- `api_client.py`: `admrul` and `admrulOldAndNew` API wrappers.
- `cache.py`: raw history detail XML cache under `.cache/admrule/`.
- `checkpoint.py`: resumable page/detail checkpoint.
- `fetch_cache.py`: `history=True` / `nw=2` history list and detail cache fetch loop.
- `converter.py`: raw XML to Markdown/frontmatter.
- `render_spec.md`: path and frontmatter rendering contract mirrored by the Rust compiler.
- `byls_metadata.py`: attachment metadata helpers.
- `snapshot.py`: source-current selection and final tree reconciliation.
- `validate.py`: frontmatter, binary files, and current source coverage.

The default fetch omits `knd` and collects all rule types with `nw=2`.
An explicit `--knd` restricts a probe to the requested types.
The collector rejects incomplete pages, duplicate serials within a query, and changing totals.
A full successful fetch moves XML absent from both lists and the verified current selection into `admrule/retired/` after saving the selection.
Python and Rust retain this XML in publication history. Active XML takes precedence for duplicate serials.
The cache analyzer includes archived XML with the same precedence.
Failed or partial fetches do not archive XML.
Detail responses must contain the requested serial before they replace cached XML.

Existing exceptions for malformed XML and HTML responses are in `data/known_detail_failures.yaml`.
Each exception matches a recorded error and has an expiration date.
The collector counts these failures as `known_failures` and retries them on each fetch.
An HTTP 200 HTML error page whose SHA-256 matches an unexpired entry for that serial ends the current request immediately. A later transient 404 can otherwise hide the verified response. Unrecognized pages and HTTP errors still follow the normal retry policy.
Unknown serials, changed errors, and expired exceptions still stop a full fetch.
An exception cannot bypass the required detail for a listed current rule.

The collector handles an explicit no-match XML response independently of the exception list.
It waits and requests the same serial again. A valid second response follows the normal validation and cache path.
Two explicit no-matches never replace XML or mark a serial as processed.
If either inventory still lists the revision, the collector reads both lists again and forces a live check of any disputed serial still present.
It waits 30 seconds before restarting and allows one further restart after 90 seconds for a different missing revision.
Repeated disagreement for the same serial stops collection before replacing the snapshot or archiving XML.
Transport errors, malformed responses, and unexpected serials cannot confirm withdrawal.

`import_admrules.py` writes revisions in `발령일자`, `행정규칙일련번호`, path order.
The rule identity is `행정규칙ID`, falling back to `행정규칙일련번호` only when
the ID is missing. Repeal codes `200404` and `200410` delete the latest file
for that identity. `200407` (`폐지제정`) writes a replacement body.
If the code is absent, the converter compares the exact names `폐지` and `타법폐지`.
Earlier text remains in Git history.

## Current selection

A full fetch also collects `nw=1` without a date or kind filter.
This response includes historical rows, so only rows marked `현행` select a current revision.
Explicit repeals are recorded as exclusions.
The pipeline saves `.cache/admrule/current_snapshot.json` after all selected details are available.
Its schema contains `schema_version: 1`, `observed_on` (KST date), `rules` (ID to serial), `excluded`, `supplemental`, and `conflicts`.
A missing search row does not prove repeal.
The pipeline rechecks absent candidates whose latest cached detail says `Y`.
It retains a candidate if the live detail still says `Y` and records this discrepancy in `supplemental`.
Daily updates recheck these retained rules even outside the publication window.
If the current list omits a rule, the pipeline probes its live detail.
Only repeated explicit no-matches for an unlisted candidate can add `live_detail_no_result` to `excluded`.
Daily updates check the unfiltered history before accepting such exclusions outside the publication window.
It preserves cached XML and publication history and retries the excluded detail on later runs.
This exclusion does not establish legal repeal.
A no-result response for a listed current rule still stops the update.
API errors or unexpected response roots stop this recheck without replacing the selection.
`conflicts` records selected rows whose cached detail still says `N`. The selection preserves these rows instead of silently dropping them.
The selection follows the API classification. It does not infer legal validity from an effective date alone.
If the current list selects an older revision than the history list, previous snapshot, or published tree, the pipeline rechecks the competing details before saving a snapshot.
A unique live current revision can replace the listed revision once its effective date has arrived.
A newer revision that explicitly returns no result remains in cached history and is recorded in `excluded`.
If every later candidate returns that response, the sole current listing has the same priority as it would on a fresh runner.
Its live detail must still match the ID and serial. A live `N` is recorded as `current_list_detail_disagreement`.
If a later detail is available but none of the competing details is current, the update stops.
If an omitted ID's serial is now assigned to a different ID, the selection records the reassignment only when the live status agrees with the selected revision for that new ID.
The older revision can stay current when the live details confirm that selection.
An ambiguous result stops the update before replacing the snapshot.
The pipeline records a corrected selection as `older_current_list_revision` in `conflicts`.

Full rebuilds preserve publication history, then materialize this selection.
If the final tree differs from the history tip, the rebuild records the complete adjustment in one commit dated on the observation day.
A full Python rebuild with `--commit` requires a fresh Git repository.
A repeal whose predecessor is absent still creates a publication commit, with no file changes.

The daily cache refresh reads the published branch history and requests missing XML for previously published serials absent from the list. Recovered XML moves to `retired/` during pruning. Keep the previous Git tip under an archive ref to preserve historical revisions whose detail endpoint returns no result.
When the published branch is available, both collection and daily import recheck cached historical revisions that have never been published. This includes future issues marked `연혁` even in `nw=1`. A failed recheck cannot publish a stale cached copy. Previously published revisions retain their original Git blobs.
A future revision remains in history while the selected earlier revision remains in `HEAD`.
A full Git rebuild requires the snapshot. When only rendering old XML or running a limited probe, the output shows publication history. A cached `현행여부=N` is an observation about the revision, not a dated repeal. Only explicit repeal revisions delete a document during replay. Pass `--published-repo` to the full cache fetch to compare the selection and body with the existing checkout.
Limited compiler probes do not apply the full snapshot.
Full Python imports validate the snapshot and its selected details before they write files.
Both implementations require a canonical `YYYY-MM-DD` observation date.
New snapshots include `required_body_ids`, the selected IDs whose text or original document attachments must remain available.
The pipeline retains this requirement while an ID remains selected.
Python import and Rust compilation stop before output if these IDs provide neither text nor original document attachments.
When the entire API body is an instruction to click the site's attachment button, only the original file links satisfy this check. A notice alongside actual provisions leaves the text intact.
The publication validator also rejects `parsing-failed` for these IDs.
Old snapshots without this field remain readable. Regenerate them with the pipeline before recovery.
Rules without source text or original document attachments from the start can retain their existing notice.

Daily updates collect this selection beyond the 14-day publication window.
They refresh a selected cached detail if its `현행여부` remains `N`.
If a selected ID differs from its cached detail, the pipeline refreshes that detail.
If the refreshed ID still differs, the pipeline stops before it saves the selection.
Before publication, daily updates compare each selected cached document with the published document.
If the text differs, the document is missing or the list shows changed issue metadata, they fetch the selected detail again, including cached `Y` records.
The daily and full collectors discard inconsistent list pages and restart from page one after 30, 90 and 180 seconds at most. They allow one separate immediate restart if a current detail disappears or two detail observations conflict. Persistent inconsistencies stop the run. The previous selection supplies the original ID even if an attempted refresh has already changed its XML.
A failed fetch or identity mismatch stops the update before publication.
A lost body stops the update if the published document previously contained text or original document attachments.
The update reports the additional published-body detail checks as `snapshot_refetched`.
The daily update tests new revisions in a detached worktree and fast-forwards only if the resulting files match the verified selection.
If a historical backfill, activation, withdrawal, or correction requires a different tree, the daily update reports `rebuild required`.
The Actions job passes `--review-dir` with a fresh directory and explicitly withholds publication on this condition.
On weekdays a failed incremental comparison triggers a full source check in the same run.
On Saturday and Sunday in Asia/Seoul the job starts with that check to detect late historical filings outside the 14-day window.
The full check reads both lists, fetches missing historical XML and verifies every selected detail against the live service even if the published document, list metadata and cached XML still agree. This catches changes to the body or attachments under an existing serial.
It checks the request budget for uncached details and current rows after pagination. Current status disagreements reflect the refreshed detail.
The administrative rule and cache refresh workflows use the same daily ledger and 300,000-request budget. Both reserve 30% headroom. This is an operational limit, not a published service quota.
Each live detail request counts once per HTTP attempt, including retries and no-match confirmations. Cache hits do not consume this budget.
The job retries incremental publication against the verified inventory. If the comparison still fails, it builds a separate candidate immediately and reports the differences from that second comparison. A failed source check stops the job before candidate creation.
The cache and publication jobs share a full checkout. Before cloning, the builder rejects shallow history and checks for missing objects. It refetches the exact published revision without a filter if a previous partial checkout omitted historical blobs. A second inventory must confirm completeness.
The candidate reuses the published issue messages, dates and Git blobs, inserts new issues in publication order and projects the verified current tree in at most one final commit.
Only serials in the latest inventory or independently verified current selection can enter the published history for the first time. The review lists cached serials outside both sets and the published history in `unlisted_unpublished_serials`. These XML files remain available for offline archival builds. Previously published revisions remain in the candidate even if the source withdraws them.
This preserves the original text of a serial even after a correction to its XML.
Validation checks all events, selected IDs, paths, bodies and Git object integrity before upload.
The `admrule-candidate` artifact holds a report and a Git bundle based on the recorded publication SHA.
Verify the bundle against that base and inspect `refs/heads/rebuilt` in a separate checkout. Review every removal and listed serial without XML.
Replacing main requires separate approval and a preservation branch at the verified old HEAD. Candidate creation never pushes a branch.
Partial workflow probes cannot push and do not apply the global selection.
Import deduplication reads the current branch history. An archive branch does not suppress a missing revision in `main`.

After a full import, make sure that the files match the selection:

```bash
python -m admrules.validate ../admrule-kr --snapshot ../.cache/admrule/current_snapshot.json
```

The validator reports missing IDs, extra IDs, duplicate IDs, and incorrect revision serials.
New source types remain in the fetch results and produce warnings.
Add a new legitimate type to `VALID_ADMRULE_TYPES` before it passes the file validator.

If inline text is absent, the converter preserves original `첨부파일명` and `첨부파일링크` pairs.
It records these files as `원문첨부` and uses `본문출처: attachment-only`.
The Markdown body links to these documents. A `별표` alone does not replace the original body.
Both implementations accept original document attachments for `required_body_ids`.
