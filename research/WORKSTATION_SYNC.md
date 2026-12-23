# Workstation synchronization procedure (ARI ↔ Labor)

Goal: keep research documentation and reusable tools synchronized through
GitHub while keeping private evidence, credentials, production configuration,
firmware binaries and raw captures off Git. Monitoring and deployment remain
independent operations.

## Normal completion / publication

1. **Check state first**
   ```bash
   git fetch origin --prune
   git status --short --branch
   git branch --show-current
   ```
   Stay on the active research branch
   (`research/external-energy-management` unless the owner changes it).
2. **Protect local work before reconciliation.** If the working tree has
   modified or untracked research docs, copy them plus a diff/status manifest to
   `.private-evidence/sync-backup-<timestamp>/` before update/merge. Never
   discard local findings or force-push.
3. **Reconcile remote and local.** Fast-forward or merge
   `origin/<research-branch>` without rewriting history; for overlapping docs
   perform a 3-way review preserving findings from both workstations. Resolve
   conflicts by authoritative evidence, recording superseded statements
   explicitly instead of silently deleting them.
4. **Curate reusable research artifacts.** Put methodology, sanitized
   findings/instructions and reusable scripts under `research/` and
   `docs/research/`. Review each file individually; remove machine-specific
   absolute paths where practical. Never stage `.private-evidence/`, raw data,
   firmware binaries/listings, configs, credentials, database files or
   third-party binaries/dependencies.
5. **Validate focused research changes.**
   ```bash
   bash research/verify_research.sh --changed
   git diff --check
   python3 scripts/verify_docs.py
   git status --short
   ```
   `--changed` validates only affected models/analyzers/dependencies; use
   `bash research/verify_research.sh --all` when complete preserved-evidence
   reproduction is required. Run targeted application tests only if application
   source changed; a research-only change does not require the full application
   regression suite (see [`docs/testing-workflow.md`](../docs/testing-workflow.md)).
6. **Commit and publish research** with descriptive logical commit(s):
   ```bash
   git add <explicit-files>
   git diff --cached --stat && git diff --cached --check
   git commit -m "docs(research): ..."
   git push origin research/external-energy-management
   ```
7. **Verify synchronization**
   ```bash
   git status --short --branch
   git rev-parse HEAD
   git ls-remote origin refs/heads/research/external-energy-management
   ```
   Local HEAD and remote branch must match and research work must no longer
   appear as uncommitted changes.

## Separate private-evidence transfer

Git is for research docs/tools, not raw evidence. If raw experimental evidence
must move between workstations, transfer it separately through an approved
private channel into `.private-evidence/` with its SHA-256 manifest; never add
it to Git. The receiving workstation re-verifies hashes and runs
`research/verify_research.sh --all` plus available offline reproduction checks.

## Production boundary

Do not restart monitoring, deploy/update services, change inverter/logger
settings or alter gateway configuration as part of a research publication.
Keep production monitoring ownership unchanged and consult
`docs/application-lifecycle.md` before any separately authorized lifecycle
update. A clean Git working tree is a precondition for lifecycle work, not
authorization to perform it.
