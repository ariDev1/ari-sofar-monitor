# Why does Labor charge in Self-use? BTS 5K firmware and the 10 kW swap

28 December 2026 · ARI and Labor · Research record · Physical cause unresolved

**The new 10 kW inverter reportedly charged at about 100 W in Labor with the same displayed V120005 version as ARI.** This weakens explanations based solely on inverter rating or the displayed HYD version. The swap kept the Labor battery, metering and AC installation together. It cannot isolate any one of them.

The battery firmware comparison gives us two separate questions. The battery management system (BMS) changes how much charge it permits in cold conditions. The power conversion unit (PCU) appears to have changed how it derives a voltage reference. The second finding gives us a testable explanation for a difference at low power. Neither finding establishes what requested 100 W.

## 1. What changed at Labor

| Evidence | Original Labor | Replacement at Labor | ARI |
|---|---|---|---|
| HYD three-phase rating | 8 kW | 10 kW | 10 kW |
| Inverter firmware | V112351 | V120005 on LCD | V120005 |
| Protocol | 01.08 | Verify on this unit | 01.36 previously |
| BMS | Same Labor station | Both V010012 | V010033 |
| PCU | Same Labor station | Both HW 2.00, V010014 | V010033 |
| Battery distribution unit (BDU) | Same Labor station | HW 1.00, V010008 | V010011 |
| Charging evidence | Archived Self-use series | Operator reported ~100 W in Self-use | ~100 W previously reproduced in Passive |

The 28 December LCD photos establish the replacement configuration. Austria TOR-A cos phi, PF 1.00, Self-use, EPS enabled, unbalanced support enabled, parallel control disabled, feed-in limit disabled, IV scan disabled and meter identification successful. Meter identification alone leaves the measurement source, CT orientation and phase mapping unresolved. ARI previously tested PF 0.98. Recheck both active configurations and each ARI module before comparison.

The photos show equipment identities and settings. The reported charging observation has no matching synchronized series here for duration, PV, battery energy or grid exchange. Keep it separate from the following [22 December comparison](labor-selfuse-phase-control-and-ari-comparison-20261222.md) with the **original** Labor inverter, zero reported PV and delta capacitors connected at LOAD.

| Window mean | Labor phase C, 249 samples | ARI comparison, 2,298 samples |
|---|---:|---:|
| Battery active power, positive into battery | +77.67 W | −51.67 W |
| Inverter active power, native sign | −59.64 W | +73.93 W |
| PCC current metric | 7.45 A | 7.69 A |
| LOAD/EPS magnitude | ~161 W | 171.05 W |
| Computed system load | 0 W | 75.41 W |

All 249 Labor battery samples were positive. These unequal windows differ by 129.34 W in mean battery power. Similar current magnitudes can coexist with different active power. Treat individual inverter phase powers as diagnostic where the capability mask lacks support.

At ARI the Passive mode 3 schedule `Gdes/Blo/Bup = 0/100/400 W` supplied an explicit 100 W lower battery bound. That success establishes an achievable operating point. Self-use has its own control logic. Distinguish the [HYD manual](https://www.sofarsolar.com/upload/file/20250528/1748397544018094536.pdf) §7.3.1 small-imbalance region below 100 W, periodic maintenance charging and an imposed Passive bound. A common number alone cannot link those mechanisms.

## 2. Compare the correct signals first

The [firmware scaling study](bms-pack-telemetry-firmware-scaling-20261227.md) traced HYD response builders at file offsets `0x4B7C0` and `0x4F69C`. The conversion follows the inverter generating the register response. The replacement makes a permanent scaling rule keyed to the Labor site particularly risky.

| Register | V112351 | V120005 |
|---|---:|---:|
| 0x9010 signed current | 0.01 A/count | 0.1 A/count |
| 0x9011 cell average temperature | 1 °C/count | 0.1 °C/count |
| 0x900E capacity candidate | ×0.1 | ×1 |

For example, raw current 60 meant 0.60 A on the original Labor unit. Applying the newer scale would produce 6 A. Preserve raw words, firmware and timestamps together. Current polarity, sensor location and the capacity unit need independent confirmation. Verify the replacement profile before combining histories.

## 3. BMS charge permission

### Cold indication and current limit are separate

The [earlier firmware review](ari-labor-firmware-semantics-independent-review.md) identified word 0 bit 12 of `0x9016/2` (combined bit 28) as a low-temperature charging indication. The default set point is ≤5.0 °C in both images. Clearing requires >5.9 °C in V010012 and >10.9 °C in V010033. At 7 °C, recent temperature history can therefore explain different flags.

The compared paths at file offsets `0x13DC2/0x13DEE` and `0x1580C/0x15838` use internal events 11 and 12 respectively. They include persistence counters above ten qualifying evaluations and a raw current condition of at least 30000. Configured values and evaluation cadence remain unknown. Check actual limits, inhibit flags and protections separately.

### Isolated lookup results

The offline investigation used Capstone decoding and isolated Unicorn Thumb execution. The tested entry and lookup offsets were `0x605C / 0x5EF4` (V010012) and `0x6C40 / 0x6ADC` (V010033). This covers selected functions with synthetic memory and inputs. It excludes the complete scheduler, sensors and real-time communication.

The older path uses an average temperature with whole-degree truncation after a +40 offset. The newer path selects the minimum temperature when the maximum is at most 26 °C and otherwise uses the maximum, with tenth-degree resolution. Both evaluate cell voltage extremes and retain the more restrictive result. State and inhibit checks can reduce the output further.

For fresh calls, set cell minimum and maximum to 3300 mV, base 1000, cap 100, temperature configuration 95, gates clear, cache 0xFF and newer state 2. The table coefficient K yields raw limit K × 1000 / 100 in this fixture.

| Uniform temperature °C | 0 | 1 | 3 | 5 | 7 | 10 | 11 | 12 | 15 | 16 | 23 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| V010012 raw | 50 | 50 | 200 | 200 | 200 | 200 | 500 | 500 | 500 | 500 | 500 |
| V010033 raw | 0 | 100 | 100 | 100 | 100 | 100 | 300 | 300 | 300 | 500 | 500 |

With minimum/average/maximum temperatures of 7/12/17 °C the outputs were 500 and 100. At 3500 mV both returned 100 at 7, 12 and 23 °C. At 3600 mV both returned zero under those conditions. Cell voltage can remove the temperature-dependent difference.

Retaining state across 0.1 °C steps produced hysteresis. Each pair below gives the temperature and new raw output.

| Direction | V010012 | V010033 |
|---|---|---|
| Warming from 0 to 25 °C | 0 → 50, 5 → 200, 12 → 500 | 0 → 0, 2 → 100, 12 → 300, 17 → 500 |
| Cooling from 25 to 0 °C | 25 → 500, 10.9 → 200, 2.9 → 50 | 25 → 500, 15 → 300, 10 → 100, 0 → 0 |

## 4. How much power could the PCU accept?

Static analysis links candidate message 0x351 to charge limits, including bytes 2–3 at a proposed 0.1 A/count. BMS builders occur at `0xA808 / 0xB960` and PCU consumers at `0x5F50 / 0x69FC` in older/newer order. Candidate 0x355 carries SOC/SOH with a clamp or range check at 100. Interpreting that value as watts would be unjustified. Candidate 0x356 carries voltage, current and temperature. Confirm these assignments against synchronized telemetry.

The reconstructed charge ceiling per module uses low-side voltage in volts and current in amperes.

```text
I_allowed = min(0.1 × raw_limit, local_limit, 2550 / V_filtered)
P_allowed = clamp(I_allowed × V_LV, 0, 2500) W
```

| PCU operation | V010014 | V010033 |
|---|---|---|
| Current selection | 0x677A | 0x70EA |
| Power conversion | 0x678C | 0x70FE |
| Power cap | 0x679A | 0x710A |
| Signed limiting candidate | 0x184E | 0x0EF0 |
| Comparisons around ±0.5 and ±3 | 0x2722, 0x275A, 0x2794, 0x27CC | 0x2B78, 0x2BB0, 0x2BEA, 0x2C22 |

The comparison units remain unresolved. A separate opposite-direction filter floor appears to change from 30 to 32. The charge model uses the same coefficients for both versions. Its 1,575 synthetic combinations varied both voltages independently over 46, 50, 53.3, 56.1 and 58 V, local limit over 0, 0.2, 1, 10, 40, 50 and 55 A, and raw limit over 0, 1, 5, 10, 50, 100, 200, 300 and 500. Equal results follow from the common equations. Full DSP execution remains untested.

**ARI sanity check.** At 7 °C a raw 100 implies 10 A per module under this interpretation. Two ideal modules at 53.3 V feeding a 400.5 V bus give `2 × 10 × 53.3 / 400.5 = 2.66 A`. ARI reported a dynamic limit of 2.66 A on 25 December. The inputs come from different observations and ignore conversion losses. A 100 W charge at 400.5 V needs only 0.25 A. That leaves substantial headroom in this example. A reduced ceiling alone poorly explains why Self-use would settle near zero.

## 5. A testable PCU voltage hypothesis

The older PCU contains 405 near `0x260A` and `0x2692` and a related 375 value. The newer code at `0x76CE–0x7700` appears to initialize a state at 54, filter a candidate minimum low-side voltage u and apply a gain. A candidate consumer is at `0x2A70`.

```text
x_next = clamp(x_previous + 0.001 × (u − x_previous), 50, 54)
R = 7.5 × x_next
```

The implied range is 375–405 V. At a sustained 53.3 V the candidate settles toward 399.75 V. At 52.7 V it approaches 395.25 V. Near 54 V the proposed fixed and variable references converge, making those observations poor discriminators. The filter closes roughly 63% of a step in 1,000 invocations away from the clamps. The invocation period, signal source and conditions under which R controls the bus remain unresolved. A measured HV voltage can differ from an internal reference.

| Historical observation | LV / HV (V) | Selected PCU power | Nearby inverter battery power |
|---|---|---:|---:|
| [Labor, original unit](ari-pcu-labor-stage1-permanent-readonly-20261227.md), sample 1 | 52.7 / 400.2 | 50 W | 90 W |
| Labor, sample 2 | 52.6 / 406.1 | 10 W | 60 W |
| Labor, sample 3 | 52.7 / 402.0 | 40 W | 30 W |
| [ARI candidate registers](ari-pcu-candidate-registers-readonly-20261225.md) | 53.3 / 399.0 | 0 W at 0.1 A | ~100 W |

ARI lies 0.75 V below the variable prediction. Three Labor readings span 5.9 V with only 0.1 V of LV variation. These points cannot identify a slope. A selected module, 10 W reporting increments and unequal timestamps also preclude a direct loss calculation from the power columns.

## 6. What would distinguish the explanations?

1. **Validate acquisition first.** Confirm the active unit, protocol, scaling, meter source, PF setting, time alignment, module identity and freshness. Preserve the existing single acquisition owner. Use available read-only snapshots and record missing signals explicitly.
2. **Compare like operating states.** Collect repeated stable Self-use windows of at least 18 minutes with zero PV verified, capacitor configuration recorded and no maintenance charge. Keep Passive windows separate. Record SOC, cell voltage extremes, temperature history, charge permission, faults and limit headroom. The window length is a planning choice. Verify settling from the trace.
3. **Test the voltage hypothesis.** Use several naturally occurring LV plateaus below 54 V. Compare steady HV residuals against 405 V and 7.5 × clipped minimum LV. Fit within-site slopes and report spread across independent windows. A slope near 0 supports a fixed reference and one near 7.5 supports tracking, assuming the relevant loop is active. Reject a simple explanation if neither predicts held-out windows. A single selected module may miss the true minimum.
4. **Test the AC explanation independently.** Follow the [synchronized PCC comparison plan](pcc-sample-mode-chint-synchronized-comparison-plan.md). Historical 0x1060 readings differed (ARI 1, original Labor 0). Verify the replacement. Compare signed per-phase active and reactive power, phase pairing, CT direction, meter location and other loads. At the historical ARI magnitude of 6.24 kvar, a hypothetical 1° phase error contributes about 109 W via |Q| × sin(1°). This sensitivity calculation supplies no evidence that such an error occurred.
5. **Close the [energy balance](../energy-balance.md).** Integrate signed active energy at consistent AC and DC boundaries, include all sources and loads once and report missing intervals and uncertainty. At 100 W for 18 minutes expect 30 Wh. Check both module contributions where simultaneous data exist. Reactive circulation and a positive inverter battery register alone cannot establish net stored energy or its source.

Prioritize the BMS limit explanation if the allowed current repeatedly binds or an inhibit coincides with the missing charge. With ample headroom, prioritize voltage regulation and the PCC feedback path. Preserve the working Labor station as a reference throughout.

## 7. Firmware provenance and update boundary

The April 2025 and May 2026 V120005 packages contain byte-identical ESHV ARM, DM, DS and SAFETY images. Matching package payloads leave installed parameters and battery firmware independent. The HYD notes reference BTS V010028 and BDU V010010, periodic SOC calibration (30 days by default) and wake/address changes. The May bundle supplies V010033 BMS/PCU and V010011 BDU. Its battery notes describe SOC jumps and high-temperature sleep, and the BDU notes discuss EEPROM. None of these entries establishes a 100 W charging change.

The [HYD manual](https://www.sofarsolar.com/upload/file/20250528/1748397544018094536.pdf) §7.4.3 and [BTS manual](https://www.sofarsolar.com/upload/file/20240205/1707119280673037183.pdf) pp. 61–63 describe the inverter-mediated USB update route. Distinct targets include PCS, BMS, PCU and BDU. Fault 807 concerns inconsistent PCU versions. V120005 ARM loader candidates occur at 0x45586, 0x45628 and 0x456CA for BMS, PCU and BDU. Checks near 0x45878 and 0x45AF4 concern type, length or integrity. No ordering check was identified in those paths. Device bootloader acceptance, board revisions, persistent data migration, protection compatibility and recovery remain unverified.

**No downgrade is recommended.** The exact Labor BDU V010008 image is absent. V010009 is a different build. Obtain a manufacturer-approved matched set and recovery procedure before considering any change. See the [SOFAR archive](https://downloads.sofarsolar.eu/archive/?_download_type=firmware&_product=hyd-5-20ktl-3ph). This record authorizes no device writes, selector changes or firmware installation.

## Appendix A. Lookup coefficients

The table entries are unsigned little-endian 16-bit coefficients. Rows follow the cell-voltage boundaries below, with the last row serving as the terminal band. Each sequence runs from cold to hot.

| Upper boundary (mV) | V010012 at 0x18024 | V010033 at 0x1E5E4 |
|---:|---|---|
| 2900 | `0 0 0 20 20 20 5` | `0 0 0 10 20 20 20 0 0` |
| 3000 | `0 0 0 20 50 20 5` | `0 0 0 10 30 50 20 0 0` |
| 3449 | `0 0 5 20 50 20 5` | `0 0 0 10 30 50 20 0 0` |
| 3479 | `0 0 5 20 20 20 5` | `0 0 0 10 10 20 20 0 0` |
| 3599 | `0 0 5 10 10 10 5` | `0 0 0 10 10 10 10 0 0` |
| 3650 | `0 0 0 0 0 0 0` | `0 0 0 0 0 0 0 0 0` |

| Image | Nominal column boundaries (°C) | Alternate boundaries (°C) |
|---|---|---|
| V010012 | −20, −10, 2, 10, 44, 54, 60 | −19, −9, 4, 11, 40, 50, 60 |
| V010033 | −20, −10, 0, 10, 15, 45, 55, 60, 70 | −18, −8, 2, 12, 17, 40, 50, 55, 70 |

The older nominal lookup takes the first boundary at or above the input. The newer comparison becomes strict above or at 45 °C. Both saturate at the last column. Prior state matters near transitions.

## Appendix B. Reproduction identifiers

Private collection `SOFAR_BTS5K_firmware_collection_20261228.zip`, SHA-256 `8d62db5b05d5dd8aa96c017f2f45b00b1e31bb5f67133951076607f68e516376`. The historical battery files were separate from the HYD V100013-13-10 archive. The V010008 BDU is documented in the release history dated 27 February 2023 and photographed at Labor. Its code remains unavailable for comparison.

| Image | Bytes | SHA-256 |
|---|---:|---|
| PCU V010014 | 75776 | `f7c1ccd79789578243a36b68c64fa70b7aeda643b2042fae522bc347d48cdbd4` |
| BMS V010012 | 102400 | `9c82405ac72349bb7fbcd39c2c89b7256c00c766950cc38e8ec422f8b0abedbd` |
| BDU V010009 | 17408 | `9d59b2adc5ecf7d833683e9cfa44f6d387d533a7858837664449e348dddb3e28` |
| PCU V010033 | 81920 | `80082334b0ef14454b56af68d8224a4b0fa6d00cde03a7249395d3c55cd677da` |
| BMS V010033 | 132096 | `5f2ef77036e2e28ecc78ea676abb2dd56fbc4d83d15fbc181285e9ad4b8c37f2` |
| BDU V010011 | 17408 | `457f394e2aadd3a9ea19d3932e97494ed0bf0e00d17c9a148764320452eccbb6` |

Code locations above are file byte offsets. Image metadata indicates PCU TMS320F280049 (T1, ID 6, 0x08B000), BMS M483KGCAE (X0, ID 5, 0x008000) and BDU GD32F303CC (G2, ID 7, 0x08008000). Distinguish C28x word addresses from file offsets. The PCU analysis used big-endian word decoding and the [TI floating-point instruction reference](https://www.ti.com/lit/ug/spruhs1c/spruhs1c.pdf) and [C28x CPU reference](https://www.ti.com/lit/ug/spru430f/spru430f.pdf). The interpretations are project research, subject to revision with synchronized evidence.
