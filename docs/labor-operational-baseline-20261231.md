# Labor operational baseline — 2026-12-31

Status: **verified known-good operational baseline for the Labor installation**
(Workstation Viewer + Toshi gateway/local-acquisition/EMS controller). This is
a read-only operational record; no service, inverter register or configuration
was changed while establishing it. The baseline is **Self-use monitoring**:
inverter mode `0`, Passive schedule `0/0/0`, EMS controller `monitoring`, no
outstanding restoration obligation. The ARI/Omarchy installation is outside
this baseline and was not changed. **Later deployment note:** the subsequent
2026-12-31 `11fb23c` operator-control deployment and its isolated Toshi
controller snapshot are recorded in
[deployment-revisions](deployment-revisions.md); the final operator-interface
milestone tags (`operator-interface-milestone-20261231-viewer` at `09f65fb` and
`operator-interface-milestone-20261231-controller` at `11fb23c`) and the
complete milestone/remaining-acceptance record are in
[operator-interface-milestone-20261231](operator-interface-milestone-20261231.md).
This document remains the preserved Labor baseline and rollback reference; its
baseline tags and outside-Git bundles were not modified.

## Verified revisions

| Component | Host | Running revision / identity | Ref |
|---|---|---|---|
| Viewer | Workstation | v0.11.0, branch `feature/autonomous-ems-controller`, clean commit `13073f156578abc08b29de429d54793200909484` | Annotated tag **`labor-baseline-20261231-workstation`** |
| RS-485 gateway | Toshi | v0.11.0, branch `feature/autonomous-ems-controller`, clean commit `fd827cc234ecb04396e8c5b593431d1c0e725b3b` | Annotated tag **`labor-baseline-20261231-toshi`** |
| Local acquisition owner | Toshi | v0.11.0; editable venv resolves to Toshi repo `src` at the same `fd827cc` commit | `labor-baseline-20261231-toshi` |
| EMS controller | Toshi | v0.11.0; editable repo at the same `fd827cc` commit | `labor-baseline-20261231-toshi` |

Workstation Viewer deployment reference:

- active deployment ID:
  `20261231T080614Z-13073f156578-fb956ee768f4-5366d1`
- immutable snapshot directory:
  `.ari-sofar-runtime/deployments/20261231T080614Z-13073f156578-fb956ee768f4-5366d1`
- source fingerprint:
  `fb956ee768f4a11167e523515d687fcd660bbd27d9280b91bb1ce91e534d9efc`
- binding fingerprint:
  `1f5c63ed5d60b9696a65556df04eca28da9631779d4cbcfa6c5bbc8b16995b48`
- launcher SHA-256:
  `db77c59938913473d19160a0a0c9f098480ad38096fc2edf448f75631cc9f366`
- preserved previous deployment:
  `20261230T111646Z-c4e7856e1162-8ad237b69d30-2ee53a`

Toshi has no running Viewer: the Toshi `ari-sofar-monitor.service` is
inactive/dead. The active Viewer is the Workstation service at `127.0.0.1:8788`,
using the existing authenticated Labor tunnels to the Toshi gateway, snapshot
API and controller API.

Active Toshi user services (all enabled and running):

- `ari-sofar-gateway.service`
- `ari-sofar-local-acquisition.service`
- `ari-sofar-ems-controller.service`

## Verified operating state

Direct gateway Modbus FC03 readback and controller status at baseline
verification (`2026-12-31 ~09:21–09:26 UTC`):

- `0x1110/1` operating mode: raw `[0]` — **Self-use**
- `0x1187/6` Passive schedule: raw `[0, 0, 0, 0, 0, 0]` — Gdes/Blo/Bup all 0 W
- `0x1184/2` timeout/action: raw `[0, 0]` — timeout/action disabled/0
- `0x0404/1` operating state: raw `[2]` — on-grid
- `0x0405/12` and `0x0432/12` fault words: all supported words zero; no
  active/unknown active fault bits reported
- BMS alarms `0x9016/2`: raw `[0, 0]`

EMS controller state:

- `execution.state`: `monitoring`
- `reason`: `restored_and_stopped`
- `restoration_required`: `false`; `restoration_verified`: `true`
- autonomous ownership: `held: false`; local/gateway leases released
- `last_verified_actual`: mode `0`, schedule `[0, 0, 0, 0, 0, 0]`,
  timeout/action `0/0`, operating state `2`
- `start` action remains available; `stop-restore` is unavailable because there
  is no restoration obligation. The stored controller configuration still
  remains the **Fixed Passive** profile (`profile = "fixed_passive"`,
  desired mode 3, Gdes 0 W, Blo 100 W, Bup 400 W). In `monitoring` it performs
  no physical writes; pressing **Start EMS** or **Transfer & Activate** would
  intentionally re-enter autonomous Fixed Passive regulation and is not part of
  normal Self-use monitoring.
- Viewer manual-control handover still reports the EMS monitoring state; use
  the normal **Take manual control** handover if manual Inverter Control is
  needed.

## Preserved rollback configuration (outside Git)

Credentials/token files are explicitly excluded from both baseline bundles and
from Git. Owner-only token files remain only in their existing private
locations.

### Workstation bundle

Path:
`/home/rene/ari-sofar-monitor/.ari-sofar-runtime/baselines/20261231T092659Z-labor-baseline/`

Contains an owner-only copy of the active deployment pointer
(`workstation/active.json`), dependency marker, launcher, active deployment
`release.json`, current private Workstation configuration files (Viewer/EMS and
other local configs), the Workstation Viewer and Labor tunnel systemd user
units, Git references, and `SHA256SUMS`. The bundle is under the Git-ignored
`.ari-sofar-runtime/` tree.

### Toshi bundle

Path:
`/home/rene/.local/state/ari-sofar-baselines/20261231T092659Z-labor-baseline/`

Contains owner-only copies of `controller.toml`,
`autonomous_authorization.json`, local-acquisition `config.toml` and
`profiles/inverter_lab.toml`, `gateway.toml`, the three Toshi systemd user
units, Git references, and `SHA256SUMS`. No `*.token`, `token`, or
`command_token` file is included.

## Exact rollback procedure

These steps are for an explicit future rollback operation; they were **not**
executed during baseline establishment.

### A. Workstation Viewer rollback

1. Fetch tags and verify the baseline commit:
   ```bash
   cd /home/rene/ari-sofar-monitor
   git fetch --tags origin
   test "$(git rev-parse labor-baseline-20261231-workstation^{commit})" = \
        "13073f156578abc08b29de429d54793200909484"
   test -f .ari-sofar-runtime/deployments/20261231T080614Z-13073f156578-fb956ee768f4-5366d1/release.json
   ```
2. Preferred lifecycle rollback when the baseline is the preserved previous
   deployment (normal after the first UI-development deployment):
   ```bash
   ./update-sofar-monitor.sh --rollback
   ```
   This validates schema/config compatibility, stops the running deployment,
   activates the preserved baseline snapshot through the immutable launcher,
   verifies the running deployment ID/revision, and preserves the stopped/running
   state.
3. If the baseline is no longer `active.json.previous`, preserve the current
   pointer first and restore the baseline pointer from the baseline bundle only
   after confirming its snapshot and `release.json` still exist; then use the
   controlled lifecycle restart/start path rather than editing the inverter or
   starting a second process. Re-verify with:
   ```bash
   curl -fsS http://127.0.0.1:8788/api/v1/application
   ```
   Require `deployment_id == 20261231T080614Z-13073f156578-fb956ee768f4-5366d1`
   and `running_revision == 13073f156578abc08b29de429d54793200909484`.
4. If the private Workstation configuration was altered, restore from
   `workstation/config/` in the baseline bundle, verify against its
   `SHA256SUMS`, and keep token files in their existing private locations. Do
   not commit restored private configuration to Git.

### B. Toshi services rollback

1. On Toshi, fetch tags and verify the baseline commit:
   ```bash
   TOSHI_HOST=<existing-labor-ssh-host>
   ssh -i ~/.ssh/ari-sofar-labor -o IdentitiesOnly=yes -o BatchMode=yes \
       -o StrictHostKeyChecking=yes rene@"$TOSHI_HOST" \
       'cd /home/rene/ari-sofar-monitor && git fetch --tags origin && \
        test "$(git rev-parse labor-baseline-20261231-toshi^{commit})" = \
        "fd827cc234ecb04396e8c5b593431d1c0e725b3b"'
   ```
2. Ensure the Toshi working tree is clean; then check out the baseline tag
   (detached or on a rollback branch), without overwriting local work:
   ```bash
   git switch --detach labor-baseline-20261231-toshi
   test "$(git rev-parse HEAD)" = "fd827cc234ecb04396e8c5b593431d1c0e725b3b"
   ```
3. Only if Toshi private configuration was changed, back up its current files,
   restore the files under `toshi/config/` from
   `/home/rene/.local/state/ari-sofar-baselines/20261231T092659Z-labor-baseline/`,
   verify against `SHA256SUMS`, and restore owner-only modes (`0600`). Do not
   copy or replace any token files.
4. Restart only the three Toshi user services after verifying no manual control
   session or unresolved physical write is active:
   ```bash
   systemctl --user restart ari-sofar-gateway.service \
       ari-sofar-local-acquisition.service ari-sofar-ems-controller.service
   ```
   Then verify active/enabled services, `service_version = 0.11.0`, controller
   state `monitoring` with `restoration_required = false` and inverter readback
   mode `0` / schedule `0/0/0`. Software rollback must not change inverter
   settings or start autonomous Passive regulation.

### C. Restore source development context

The baseline revisions are immutable tags. Keep UI development on the separate
branch `feature/operator-interface-simplification`, created from the baseline
Workstation revision `13073f1`. If a future rollback also needs the local source
tree at the baseline, use the relevant annotated tag rather than rewriting
published history or moving tags.
