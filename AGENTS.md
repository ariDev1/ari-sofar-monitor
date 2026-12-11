# Mandatory engineering principles

Measurement first. Interpretation second. Never the other way around.

- Preserve original Modbus register words, their signs after decoding, timestamps, timing, repeated values, unusual values, and missingness. Never adjust, invert, replace, clip, smooth, filter, or normalize evidence.
- Keep raw registers, decoded quantities, and calculated quantities in separate data layers. Every decoded quantity must identify its raw evidence and decoder version.
- Communication validity is distinct from physical measurement accuracy. Documented definitions are distinct from experimentally validated definitions.
- Visualization must never be authoritative for measurement truth.
- Treat unexpected electrical behaviour as a research observation, not automatically an error.
- This project is read-only: Modbus function code 03 only. Never write configuration, control devices, modify firmware, scan registers without authorization, or alter logger configuration.
- No cloud service is required. Do not expose logger ports to the public internet.
- An unavailable device must not interrupt another device's acquisition; never fabricate data during failures.
- Keep device-specific/private configuration and operational databases out of tracked example files.
- Persist successful raw response blocks before decoding. A local decode/storage failure is not a physical communication failure.
- Use only catalogues explicitly assigned to each device; retain catalogue and decoder identities with evidence.
- Database schema changes require versioned additive migrations and evidence-preservation tests.
- Public fixtures must not contain device/logger serials or private network configuration.
- The graphical service owns acquisition once per configured local physical channel; browsers only query persisted evidence and must never start workers or invoke Modbus.
- Browser/WebSocket notifications are not measurement truth. Latest displayed snapshots must come from completed persisted cycles; historical points must resolve to exact stored measurements.
- Original raw words, decoded rows and backend-calculated quantities remain separate even when rendered together. Plot geometry may scale axes but must not alter evidence values.
- Cross-workstation logger ownership is operational, not guaranteed by local locks; do not claim distributed serialization.
- Keep reference Emonio source separate: its source-available license restricts company use. Do not copy reference code without appropriate licensing permission.
- Auxiliary/configuration research must gate optional multiword reads on documented per-device capability masks and a reviewed FC03 allowlist; a catalogue entry is not physical-read authorization. Never read reset-on-read/undocumented registers or write page/schedule selectors.
- A user-reported app value or physical experiment is reference context, not locally acquired Modbus evidence. The first observed state change is not the physical change instant. Preserve distinct source labels and unknown firmware applicability.
- Configuration snapshots, inverter serials and experimental results are private operational data. Do not commit raw snapshots, private reports or live screenshots.
