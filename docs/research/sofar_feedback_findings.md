# ARI / Labor • Matched firmware feedback
23 December 2026 | Offline research | V120005 and V112351

Reviewed and corrected against the repository simulator and firmware analyses
on 2026-12-23 (analysis integrated in `docs/research/ds-regulation-sign-regions-20261223.md`,
`research/CONCLUSIONS.md` and the channel-state report). The restricted-model
assumptions below are now explicit; the nonnegative-V112 result applies only
to that restricted baseline, not to Mode 3 Passive bounds or hidden-state terms.

**Decision.** The simplified Self-use sign reversal alone does not explain the observed sites. Prioritize identifying the channel state that changes the response to a fixed Passive schedule. Retain the temporary ARI DC input. No hardware commands are involved.

## From phase products to the regulator

The earlier 441-point comparison supplied identical independent x and y values to both regulator functions. This tests the functions themselves. Here both models receive the same phase products before the firmware-specific processing. The grid is synthetic and has no probability interpretation.

Let X be total P1, S the signed sum of the three internal P2 phase products, A the sum of their absolute values and q truncation toward zero to 10 W. These internal signals cannot be replaced by displayed LOAD or CHINT readings. For common additive correction k in y only and common channel sum b, the baseline equations before clipping are

    x = q(X)
    y120 = q(X − S + k)       y112 = q(X − A + k)
    F120 = x − 2 y120 − b     F112 = 2(x − y112) − b

These assume Self-use mode 0, `Gdes=P4=P5=0`, zero other offsets, default
helper/factor flags, zero scale, symmetric `[−10000,+10000] W` limits, no
firmware-specific correction added to `x`, and the same phase products supplied
to both variants (`V120` signed `S`, `V112` `A=sum|P2_i|`). `b` is a common
nonnegative channel sum. Positive F denotes the discharge side of the
regulator and negative F the charge side. Both are intermediate values, not
battery watts. `q` truncates toward zero and is monotone, so the monotonicity
argument holds off-grid/sub-LSB too.

1. With k=b=0, A ≥ 0 implies y112 ≤ x by monotonicity. Therefore F112 ≥ 0 even off the 10 W grid. **Within this restricted Self-use baseline** the model cannot generate a negative V112 argument and cannot explain the full physical installation. This is not a claim that V112 cannot charge: Mode 3 Passive lower bounds, nonzero offsets/scale, helper/factor states, `b>0`, `Z`, residual paths and plant measurements lie outside this baseline (as shown by Labor Passive/charging windows).
2. More generally A ≥ S implies y120 ≥ y112. Thus F120 − F112 ≤ −x before clipping. At x ≥ 0, even common nonzero k and b cannot produce F120 > 0 > F112. Symmetric clipping preserves that ordering. Variant-specific offsets, different plant inputs, scale and feedback states are outside this result. The historical mean x proxies differ in sign, so these sites were not a matched pair.
3. At X = −60 and P2 = (10,10,10), (k,b) = (40,0) and (0,80) both give (40,−20). A sign match alone cannot identify the responsible term. These values illustrate ambiguity and are not setting recommendations.

## Checks and boundaries

- 27,951 signed phase combinations at zero corrections. Zero gave F120 > 0 > F112. The reverse (`F120<0<F112`) occurred 13,520 times; same-positive occurred 13,520 times; zero/positive-boundary cases accounted for the remainder. 136,041 truncation comparisons and 72,500 nonnegative-X cases with varied common corrections passed.
- Regression tests: `research/measurement/test_sofar_matched_feedback.py` (exact counts, truncation/monotonicity, phase→packet→regulator equivalence in 120 cases, history convergence, allocator limits).
- 120 phase-to-packet-to-regulator cases agreed with the existing simulator after 1,500 passes. This tests software consistency. No independent hardware validation was performed; this matched-feedback review added no new disassembly (the separate channel-state follow-up documents its ARM flag-source trace).
- Passive mode, zero feedback, fixed helper state. A direct 50 and a 350 → 150 → 50 sequence converged to the same final argument by pass 50 on both variants. Default gave −50. A synthetic four-channel array of 2.5 each gave −10 under the array flag. The value 2.5 was chosen for illustration. Holding the flag fixed cannot establish how the real channel transitions occur. Passes have no established duration in seconds.
- With initial zero allocator offset, F=−50 yielded limits [−50,+440] and F=+50 yielded [−440,+50]. Both include both directions. The missing link is the downstream converter request and actual channel selection. Inferring measured battery direction directly from F would overstate the evidence.

## Loss and bus checks

Reported residual uses battery charging positive plus inverter AC output positive minus PV input. These are aggregate measurements at assumed comparable boundaries.

| Window | Residual W |
|---|---:|
| ARI zero-PV Self-use 09:25 window | +22.26 |
| Labor zero-PV Phase C | +18.03 |
| ARI external DC Passive | −4.83 |
| ARI external DC Self-use | −26.82 |

A constant additive correction cannot bring all four means to zero; the ARI 08:47 zero-PV Self-use window separately has residual +11.92 W. This does not isolate conversion losses. Labor's +18.03 W over 248.507 s corresponds to 4.48 kJ. Even complete discharge from 692.21 V to zero would require 18.7 mF of equivalent bus capacitance at that starting voltage. This is a scale estimate using mean voltage, not a measured energy change. Actual stored energy change needs effective capacitance and start/end voltages. There is no basis here for assigning the residual to bus storage or claiming net production.

## Next discriminating comparison

Use archived zero-PV ARI S1 and L12, both 0/50/400, before comparing sites. Align by verified write timestamps, compare preceding mode and schedule, BMS permissions, pack currents, bus halves, balance current, phase powers, sample age and gaps. Separate transitions from settled periods. Match initial conditions before interpreting a history effect. Test any proposed state indicator against a held-out session. If the necessary channel flags never appear in telemetry, record the ambiguity and request manufacturer definitions for the allocation and converter feedback. Keep DC-supported runs separate.

## Reproduction

Run python3 sofar_matched_feedback.py for independent mathematical checks. Add --repo followed by the path to a trusted local ari-sofar-monitor checkout to run the dynamic checks. Use normal Python with assertions enabled.

- [DS sign regions](https://github.com/ariDev1/ari-sofar-monitor/blob/e39d46b/docs/research/ds-regulation-sign-regions-20261223.md)
- [Battery converter channel state machine](battery-converter-channel-state-machine-20261223.md)
- [Simulator](https://github.com/ariDev1/ari-sofar-monitor/blob/research/external-energy-management/research/models/simulate_ds_passive.py), tested file SHA-256 8fbb9c2c51733e015c4b5dc533e63ae63e3e97bec9e7575ca85438aea3a9b971
- [Internal regulation and DC bus](https://github.com/ariDev1/ari-sofar-monitor/blob/research/external-energy-management/docs/research/ari-labor-internal-power-regulation-dc-bus.md)
- [Self-use branch and DC-supported windows](https://github.com/ariDev1/ari-sofar-monitor/blob/research/external-energy-management/docs/research/selfuse-conditional-branch-0x15a2-20261223.md)
