# Centralized read-only RS485 monitoring handover

Status: 2026-12-21, activated and verified. This document records the final
ARI/Labor centralized monitoring infrastructure, the completed handover,
verification results and the rollback procedure. It contains no credentials,
tokens, serials or private network addresses.

## 1. Final infrastructure

### ARI workstation

- Monitoring service: systemd user unit `ari-sofar-monitor.service`, **active**
  with manual startup (`auto_start = false`; unit **disabled** for boot).
- Running deployment: v0.9.2.5, commit
  `301299291d4c608ae6352ea34e5faebedf4b7293`.
- Viewer/API: loopback `127.0.0.1:8788`.
- Existing ARI tunnel: `ari-sofar-tunnel.service` **active/enabled**, local
  loopback port `18080` forwarding to the Omarchy RS485 gateway loopback port
  `8080`. Unchanged and independent of the monitor lifecycle.
- Labor tunnel: `ari-sofar-tunnel-labor.service` **active/enabled**, local
  loopback port `18081` forwarding to the Toshiba/toshi RS485 gateway loopback
  port `8080`, with pinned host key and strict host-key checking.
- Live `config.toml`:
  - ARI device unchanged: `inverter_home`, active `remote_rs485`
    (`remote_rtu`, `127.0.0.1:18080`, channel `inverter_1`), guarded physical
    control capability preserved.
  - Labor device `inverter_lab`: identity `V112351` / `01.08`, active
    `remote_rs485` (`remote_rtu`, `127.0.0.1:18081`, channel `inverter_1`,
    owner-only Labor read token); `control_enabled = false`,
    `control_commissioned_commands = []`, disabled reason recorded.
  - Labor SOLARMAN interface retained as configured inactive fallback (not the
    selected active interface and never polled).
  - Labor diagnostics candidate10 (`0.9.0-candidate10`), PCC mask exception
    disabled. ARI diagnostics remain candidate11.
  - Database `ari-sofar.sqlite`, schema v9, **6-hour retention policy preserved
    and active**.
- Gateway/read-token credential files remain owner-only (`0600`) outside Git;
  no token values or private keys are recorded here.

### RS485 gateways (both kept running)

| Host role | Service | Channel / serial | Read allowlist | Command/write capability |
|---|---|---|---|---|
| ARI gateway host (Omarchy) | active, existing | `inverter_1`, 9600 8N1, 20 ms gap, no retries | existing 40 reviewed intervals | existing guarded ARI-only 6 command rules preserved; no handover change |
| Labor gateway host (Toshiba/toshi) | active, unchanged | `inverter_1`, 9600 8N1, 20 ms gap, no retries | 69 reviewed read-only intervals | none: command unconfigured, 0 write rules, no command token |

- Both gateways are loopback-only behind authenticated SSH tunnels and use
  reviewed FC03 read intervals only.
- Existing ARI guarded control implementation, UI and gateway command rules
  were preserved untouched.
- Labor remains strictly read-only, autonomous Self-use, with physical control
  disabled/uncommissioned and no Labor control authorization.

### Labor workstation (decommissioned for centralized polling)

- `ari-sofar-monitor.service`: **inactive/disabled** (last graceful stop
  2026-12-21 13:35:31 CET); production database schema v9 with
  `PRAGMA quick_check = ok`, 24 h retention preserved.
- Obsolete workstation-local SSH tunnel `ari-sofar-tunnel.service`:
  **stopped and disabled** during this handover; its unit file and configuration
  remain preserved on the workstation for future local operation.
- No monitor worker or competing acquisition process is running on Labor.
- Toshiba gateway remains independently running.

## 2. Handover actions completed

1. Verified authenticated Labor gateway status through port `18081`.
2. Provisioned the Labor read-only token owner-only on ARI (SHA-256 verified
   without exposing contents); no command token provisioned.
3. Reconciled Labor configuration with the verified Labor Phase 0 baseline
   (candidate10 read-only diagnostics, disabled control, fallback Solarman).
4. Retrieved and verified the Labor handover archive
   (SHA-256 `61bb0f4050eb95566843f7bac822c0767eca6fb280382960b2add17006685c62`;
   internal `SHA256SUMS` all matched) and preserved/imported raw evidence
   owner-only outside Git (Phase 0 schema v9 quick_check ok; 30-minute raw
   evidence checksums and row counts verified).
5. Reconciled the research documentation additively; existing ARI findings
   preserved.
6. Stopped/disabled the obsolete Labor workstation SSH tunnel while keeping
   both RS485 gateways running.
7. Backed up live ARI `config.toml` atomically owner-only under
   `.ari-sofar-runtime/backups/` with SHA-256
   `f7745b0982a2c4260e22c9ece6a1d623a3d42e50cb694bdf87634cf8bad6a18f`,
   then activated the validated centralized configuration atomically.
8. Started `ari-sofar-monitor.service` manually (auto-start remains disabled).

## 3. Post-activation verification

- **Online status:** both `inverter_home` and `inverter_lab` acquisition online
  via `remote_rtu` (`18080`/`18081`); both gateways reachable; no active
  physical control sessions; no unresolved restorations.
- **Single acquisition ownership:** one monitor process; startup logs show
  exactly one `worker_start` for `inverter_home` and one for `inverter_lab`;
  no Labor monitor/tunnel poller; gateway serial channel ownership remains
  exclusive.
- **Viewer:** index and static assets load (HTTP 200); version/application/
  devices, latest, history, history series, energy, derived, raw, diagnostics,
  extended diagnostics, auxiliary snapshots, control GET, storage, system log,
  meters and EMS read-only routes responded successfully with valid read
  parameters. Existing guarded ARI control capability remains available;
  Labor control remains disabled/uncommissioned.
- **Clean production observation (62.4 s / 62.0 s):**
  - ARI 62/62 successful cycles, all core blocks complete every cycle, 0
    decode/storage errors; cadence median 1.000 s, one overrun, max gap 2.0 s.
  - Labor 57 successful cycles (boundary query) with all core blocks complete,
    0 decode/storage errors; cadence median 1.000 s, 3 overruns, max gap 2.0 s.
  - Gateway health: both reachable, no quarantine, no new gateway failure;
    ARI command-write/readback counts unchanged (65/65 historical; no new
    writes); Labor command-write/readback counts 0; Labor failed count 0.
- **Initial observation (92–100 s):** both devices 100 % core-block complete,
  all cycles communication-success, zero decode/storage failures; viewer
  remained functional.
- **Known pre-existing diagnostic coverage gap:** ARI gateway has 40 read
  allowlist intervals while ARI's configured metadata/candidate11 schedule
  contains 76 reviewed request intervals (33 uncovered). Those requests are
  explicit `transport_error` configuration rejections, not inverter
  communication failures; essential acquisition is complete. Labor's candidate10
  requests are fully covered by its 69-interval allowlist, but long-interval
  diagnostic plans remain subject to scheduler starvation. No gateway or
  scheduler changes were made; proposals are in
  [Energy-balance residual and regulation investigation](research/energy-balance-residual-and-regulation-investigation.md).

## 3.1 Phase A observability update (2026-12-21)

After the handover above, the reviewed Phase A observability deployment was
executed: the ARI gateway read allowlist was expanded from 40 to 69 reviewed
read-only intervals (6 guarded command rules unchanged), the fair
earliest-deadline-first diagnostic scheduler and a minimal Viewer topbar layout
fix were deployed as revision `f205c2dd015f22550459bfde964f108f1e48c5cf`
(deployment `20261221T144631Z-f205c2dd015f-82ade8c3152e-2070dd`), and the
monitor service was restarted once through the lifecycle process. The previous
snapshot `20261220T195752Z-301299291d4c-e917c4fee5b8-b56974` and original
gateway configuration remain available for rollback. Six-hour retention,
Viewer read APIs, ARI guarded control and Labor read-only/Self-use state were
preserved. Details and verification evidence are in
[Centralized monitoring observability proposal](centralized-monitoring-observability-proposal.md)
and `.private-evidence/centralized-monitoring-20261221/`. The 30-minute
post-deployment observation (14:46:34-15:17:39 UTC) confirmed core acquisition,
all configured diagnostic plan coverage, Viewer/API health, 6 h retention,
ARI guarded control and Labor read-only state; unresolved residuals are Labor
`device_metadata` deferral on the slow remote link and Labor 2 s cycle overruns
(median 1.0 s preserved), documented in the proposal §5.3 and
`phase-a-production-observation-20261221T144634Z/final-observation-report.md`.
Retained raw tables were exported read-only before expiry to
`post-observation-raw-20261221T1523Z/`.

## 4. Rollback procedure

No database rollback is required or performed: schema v9, 6-hour retention,
existing history and Viewer are preserved by configuration-only rollback.

### 4.1 Return the ARI workstation to pre-handover configuration

1. On the ARI workstation, stop the monitor gracefully:
   `./stop-sofar-monitor.sh` (refuses if a physical control session or
   restoration is unresolved; do not bypass).
2. Verify the backup checksum, then restore the pre-handover configuration
   atomically owner-only from
   `.ari-sofar-runtime/backups/config.toml.before-centralized-20261221T135007Z`
   (SHA-256 `f7745b0982a2c4260e22c9ece6a1d623a3d42e50cb694bdf87634cf8bad6a18f`)
   to `config.toml`.
3. Remove or disable `ari-sofar-tunnel-labor.service` only if the Labor tunnel
   is not wanted; keep the existing ARI tunnel `ari-sofar-tunnel.service`
   untouched and active.
4. Start or stop the ARI monitor as required with
   `./start-sofar-monitor.sh` / `./stop-sofar-monitor.sh`; keep manual startup
   (`auto_start = false`) and the 6-hour retention setting.
5. Verify `./status-sofar-monitor.sh` reports ARI via the existing tunnel and
   the restored Labor legacy state without active sessions or restoration
   issues.

### 4.2 Restore Labor local polling only if desired

1. Ensure no competing central poller remains for Labor. On the ARI
   workstation, stop the monitor or disable `inverter_lab` acquisition first.
2. On the Labor workstation, re-enable/start the preserved local tunnel:
   `systemctl --user enable --now ari-sofar-tunnel.service` (unit/config were
   preserved; host key and dedicated key file remain local).
3. Start Labor monitoring with `./start-sofar-monitor.sh`; confirm only the
   Labor worker polls the Toshiba gateway and keep Labor physical control
   disabled/uncommissioned in Self-use mode.
4. Keep the Toshiba gateway running throughout; never copy private SSH keys,
   tokens, credentials or production databases between workstations.

### 4.3 Verification after any rollback

- Confirm exactly one acquisition worker per inverter, both intended gateways
  reachable, Viewer healthy, no active control sessions/unresolved restoration,
  and Labor still read-only/autonomous. Preserve database contents, backups,
  retained research evidence and audit files; do not delete evidence to
  simplify rollback.
