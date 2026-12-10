# Adding Fabio's models to the engine and the backtest

**For Claude Code on the Mac**, which has the `favio-orderflow-scalp` skill (SKILL.md, PLAYBOOK.md, brain/01-08). Paste:

> Read atas-fabio/MODELS_GUIDE.md and implement Fabio's models from the favio-orderflow-scalp skill as it says, one
> model per commit, then push the branch.

## Where things stand
- The engine runs **models** from `src/Core/Models.cs`. Each one has a switch, a name that appears on every set-up,
  candle card and backtest report, and its own settings that a sweep can tune.
- Built so far: **ZoneReaction** (SKILL.md's core model: VAL / VAH faded from inside value, the POC as a rejector after
  acceptance outside value, delta levels) and **IVB retest (provisional)** (a guess at the initial-balance model, off by
  default, rules marked Assumed).
- Trend models (`src/Core/TrendModels.cs`), built from SKILL.md's principles with every open number a FabioParams
  setting tagged [Assumed]: **MomentumTrend**, **ReloadTrend**, **Trapped**; plus the 3-month composition edges as
  zones (`UseCompositionZones`). All off until backtested; with `ShadowModels` (on) Laya sees them in `model_watch`.
  **First job on the Mac:** compare each with its section of `brain/04_models_and_entries.md` and fix any rule or
  number that differs (say which in the commit).
- Structure models (`src/Core/StructureModels.cs`): **LockedValue** (opened outside prior value, accepted back inside,
  traded to the other edge), **Stair** (trend in steps: retest of the last step's edge) and **GapFill** (unaccepted
  opening gap traded to the prior close). SKILL.md only names them, so each is a reading in auction terms, tagged
  [Assumed]: check the definition itself against `brain/04`, not just the numbers. Off until backtested.
- Deep-charts models (`src/Core/DeepChartsModels.cs`): **BandSqueeze** (trade the compression's breakout won in the
  body, never its middle), **Explosion** (the base of an explosion out of balance holds on the retest), **DeltaPrint**
  (the session's outsized delta bar marks a level its side defends) and **DeepEffort** (trade with the side that moves
  price further per contract of aggression). Readings tagged [Assumed]; deep effort is stated on 40-range charts and
  runs here on time bars. Off until backtested.
- Watch mode (`ShadowModels`) lists on a card only the switched-off models whose rules are ALL met on it.
- IVB and ledge (`src/Core/IvbLedgeModels.cs`): **IVB-1** (profile-framed breakout of the initial balance), **IVB-2**
  (breakout bar won with aggressive delta), both with the stop at a protection level (`IvbProtection`, IB midpoint) and
  a statistical target (`IvbTargetExt`, 1 IB range). SKILL.md states the two models and the ~65-70% target but not the
  sizes: set both from the chapter. **VolumeLedge**: the edge of a volume shelf in the prior profile (reading Assumed).
  The older guess is now called "IVB retest (provisional)".
- Every set-up model SKILL.md names has a version in the engine; all are off until backtested and checked. They live in `brain/04_models_and_entries.md` and
  `brain/03_order_flow_tools.md`, which only the Mac can read.
- **Not in the engine yet** (December 2026 QA, against the skill's list of topics): retreat and passover zones, the
  trigger-point entry, strong vs weak reaction at the area, the volume + price combined set-up, mean reversion inside
  the range (deep charts), and for the pre-market plan asymmetric bias days and the balanced / P / V pre-market profile
  shapes. Laya's instructions name each one, so she reads them from the skill on the tape. **Next job on the Mac:** read
  each one's section; where the chapter gives mechanical rules, add it here as a model (switched off, in `model_watch`
  like the others), the pre-market ones as fields of `market_map`; where it is a discretionary read, leave it to Laya
  and say so in this list.

## Rules for each model
1. **Take the rules from the skill, not from memory.** Use `Grep` on the chapter for the model's name, read that
   section, and write each condition as a `Check` whose `Detail` cites it. Tag every check: `Provenance.Stated`
   (the chapter says it), `Principle` (follows from what it says) or `Assumed` (a number or detail the chapter leaves
   open).
2. **Every Assumed number is a setting.** Add it to `FabioParams.cs` with a comment `// [Assumed] ...` (or `[Stated]`
   with the chapter's number), so the sweep can tune it and the report shows it.
3. **New models start switched off** (`EnableX = false`) until their backtest and the simulator days say otherwise,
   so the live strategy does not change behind the trader's back.
4. **Same confirmation discipline.** Fabio's universal trigger is the battle of orders (one side absorbed, the other
   wins in the body), executed data only. Reuse `SetupEvaluator` helpers (absorption, confirmation, approach,
   footprint) where the chapter's model uses them; do not invent other triggers.
5. **Never weaken the risk rules** (stop on every trade, max set-ups and losers per session, flat at 16:00). A model
   gives entry, stop and target; the strategy does the rest.

## How to add one
1. `src/Core/Models.cs`, or a new file `src/Core/Model<Name>.cs`: a class derived from `SetupModel`
   - `Name` (short, shown in reports), `Description` (one line: what it trades, and the chapter it comes from)
   - `IsEnabled` / `SetEnabled` on its `Enable<Name>` field; `TunableSettings` lists its settings
   - zone models: `OwnsZone` + `EvaluateZone`; other models: `Evaluate(ModelContext c)` returning `SetupEvaluation`s with
     `Model = Name`, `Side`, `Zone` (the level traded; make one if needed), `Checks`, `Entry` / `Stop` / `Target` / `Rr`,
     `AbsorbIndex` / `ConfirmIndex` (indexes into `c.Bars`)
2. Register it in `ModelRegistry.All`.
3. Needs data the context lacks (VWAP, overnight / London levels, gap, swing levels, CVD ...)? Add a field to
   `ModelContext` and fill it in `FabioEngine.Evaluate` from the engine's existing state. Do not recompute it in the
   model.
4. Tests in `tests/FabioOrderflow.Tests/`: one synthetic scenario where the model must fire (with the exact entry /
   stop / target) and one where it must not (each required check failing once). Look at `Program.cs` `TestEngineLong`
   and `Synth` for how scenarios are built.
5. Check: `dotnet run --project tests/FabioOrderflow.Tests` (all pass), `./backtest.sh list` (the model and its
   settings), `./backtest.sh models --bars data/DEMO.bars.gz` (it runs; demo numbers mean nothing).
6. Add a row for it in `SPEC.md` and `FABIO_TOOLS.md`, and add it to Laya's instructions if the card needs a new field.
7. Commit (one model per commit) and push the branch.

## Then, on real data
`./backtest-atas.sh` (ATAS export) or `./backtest.sh models --bars data/ES.bars.gz` (Databento) compares every model
alone and all together, in- and out-of-sample. Tune a model with
`./backtest.sh sweep --bars ... --set Enable<Name>=true --set EnableZoneReaction=false --grid "<its settings>"`, and
paste the chosen settings line into ATAS ("Engine settings from the backtest").
