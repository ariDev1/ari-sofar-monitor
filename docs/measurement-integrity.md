# Measurement integrity

## v0.3.7 device information

Discovery remains a separate opt-in auxiliary evidence layer on the owning
worker, not a live electrical measurement or browser-initiated probe.
Individual last-successful decoded observations retain raw-block identity,
timestamp, assigned catalogue, decoder and provisional semantics; partial
discovery sequences are not published as successful snapshots. Previously
observed values may be stale and are labeled as such. A configured battery
capacity is only a local reference; free-text descriptions are never parsed
into technical evidence. BTS 0x9000 candidates are research definitions only,
not reviewed read authorization. See
[device discovery](device-discovery.md) and
[local information coverage](local-information-coverage.md).

## v0.3.0 research evidence

The user-reported On Grid isolation experiment is a physical observation, **not** a locally recorded transition. Optional state reads have independent timestamps and only establish the first observed change between completed cycles. Auxiliary raw words are committed before decoding, including malformed lengths and failed requests. `unsupported_by_mask`, `mask_not_acquired`, and `deferred_for_electrical_priority` indicate **no request took place**, not an inverter response or a measured zero. Auxiliary snapshots retain catalogue/decoder identities and unknown firmware applicability. A raw difference in settings does not imply comparable semantic definitions or prove electrical causation. Unknown enum values stay numeric; unusual readings and repeated unchanged snapshots remain evidence. Previously recorded candidate1 U64 mask JSON values are returned as decimal strings over HTTP to avoid JavaScript 53-bit precision loss; raw four-word arrays remain authoritative. New decoders format masks as hex strings without modifying past rows.

The requirements in `AGENTS.md` are mandatory. Raw unsigned register words are stored exactly as returned, including unchanged consecutive values. Signed interpretation occurs only in a versioned decoded layer using two's-complement rules specified by the catalogue. No sign inversion or replacement of missing values occurs.

Communication success means a Modbus response was received with the requested word count; it does not prove the physical quantity or semantic mapping is accurate. Missing/failed blocks are represented as communication outcomes with no fabricated measurement rows. A successful response can still have unverified physical semantics.

The raw block is committed before decoder execution. Decoding errors and decoded-row storage errors are recorded separately from communication outcome; request latency is measured around the transport request only. Bounded CSV/JSONL exports retain complete block words (including unmapped words and unsuccessful requests) and the available catalogue, decoder, timing and outcome provenance. Missing values are never filled with zero. Identical successful samples remain valid records; freshness is based on latest acquisition state and age, not value changes alone.

Display output is informational. Calculated quantities are never written over acquired or decoded evidence. Catalogue semantic and sign status are visible alongside decoded readings.

The v0.2.0 browser obtains its evidence from read-only SQLite queries; a WebSocket notification only tells it to fetch new persisted rows. Switching inverters clears the previous visualization context and generation-checks delayed responses. The latest live snapshot references a **completed** cycle to avoid displaying a partially acquired three-block cycle as a complete observation. Each raw word, including unknown words, remains available in the raw inspector. A point on the discrete history plot carries a persisted measurement ID, and clicking it or navigating by keyboard loads exact raw-word/decoder/timing provenance. Overlapping dots still represent separate rows. Pausing browser rendering never pauses acquisition.

Energy integration is a separate derived layer. It uses actual timestamps, only interpolates adjacent samples within the explicit maximum interval, reports coverage and rejected gaps, and separates positive, negative and net energy. The linear interpolation/constant interval assumptions do not modify measured power. Power-factor calculations use P/S only for positive S and do not clamp results; values outside [-1, 1] are retained and flagged as mathematically unexpected.

The web energy endpoint obtains successes and known failures from the same authoritative database and refuses to integrate when its bounded query would omit part of the interval. Reported totals and calculated phase sums are displayed independently; inverter AC voltage is never silently assigned to PCC currents. Candidate reactive power and power-factor registers remain provisional even when they return zero. Nothing displayed confirms physical sign convention or energy origin.

In v0.3.6 the latest-cycle and historical calculated-series inputs are annotated from **their own stored AC response mask**. A decoded reactive-power zero on an address declared unsupported by that mask remains in its original measurement row and raw response, but cannot contribute to ΣQ, ΔQ or a reported-total P/Q comparison. The same rule applies to other derived quantities using unsupported AC inputs. All three supported same-block phase readings are required for a complete sum; an unavailable input does not become zero. An absent mask remains unknown, not proof of support or lack of support; its provisional semantic status remains visible. Device-reported total Q is not modified or replaced by unsigned nonactive magnitude.

The assigned G3 catalogue calls `ac_voltage_l1/l2/l3` **inverter AC** voltage (0x048D/0x0498/0x04A3), whereas `pcc_current_l1/l2/l3` and PCC P/Q/PF are identified at the PCC. Neither that catalogue nor the project documentation establishes phase voltage at the PCC or validates inverter voltage as a PCC proxy. Therefore PCC phase S=U×I, N=√(S²−P²) and PF=P/S remain **unavailable**; the viewer does not create corresponding channels or substitute inverter voltage. Inverter phase S/N/PF continue to use explicitly same-block co-located inverter quantities; S=0 withholds calculated PF and |P|>S withholds N rather than clamping it. The reported total S is not replaced by a phase sum. The history energy table converts backend kWh results only for display (one unit per table); its Total is integrated from the independently reported total power channel, not from summed phase energies. The visible plotted-point count counts individual stored points across selected series, not acquisition cycles.

In v0.2.1, the requested start/end define the energy coverage denominator, including unobserved leading/trailing portions. No extrapolation occurs; no-coverage results have null energy, not measured zero. Internal gaps and channel-specific communication/decoding/storage failures (plus persisted coordination failures) exclude integration intervals. An unpersisted failure cannot be reconstructed, so a gap exceeding the documented maximum interval is excluded, while shorter otherwise-unrecorded failures remain a limitation. Each displayed series has independent energy; phase sums and reported totals are not merged. Shared-block calculations carry original measurement IDs and time references, while the SVG retains the original timestamps and values. Manual Y range only changes geometry and marks off-screen points. Engineering rounding is presentation-only; the inspector and CSV/JSONL exports retain stored precision.
