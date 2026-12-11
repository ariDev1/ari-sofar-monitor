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
