# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

TOI (Telescope Operator Interface) is a PyQt6 desktop GUI application used by telescope operators at an
observatory (OCA — telescopes `wk06`, `zb08`, `jk15`) to control mounts, domes, instruments, and observation
plans in real time. It talks to observatory hardware/services via a NATS-based messaging backend
(`serverish` Messenger) and the `ocaboxapi`/`obcom` client libraries (private `araucaria-project` git repos
pulled in as dependencies, not vendored in this repo). Comments, variable names, and commit messages are a
mix of Polish and English — this is normal and not a localization bug.

## Running the app

Requires uv and Python 3.11–3.14 (`>=3.11,<3.15`). Moved from Poetry to uv on 2026-11-25 (`[project]` + hatchling;
TOI's flat root modules are installed editable via `[tool.hatch.build.targets.wheel] include`).

```
uv sync
uv run toi              # or .venv/bin/toi (no sync); ./toi.py only inside an activated .venv
uv run nw               # runs nats_watch.py (standalone NATS message inspector)
```

Git dependencies are in `[tool.uv.sources]`. tpg is frozen (no further development): pinned to tag `v1.2.0`; all git deps
are public and fetched over https (no ssh keys or tokens on the observer machines). Update the rest with
`uv lock --upgrade` (or `--upgrade-package ocabox`).

The app reads `toi_config.yaml` (telescope list, NATS host/port, per-telescope paths; also `focus_step` /
`focus_method(s)` per telescope, `toi.oca_manual_url`, `toi.requests_json`, `toi.observers_reset_ut`, `toi.alive_subjects`, `toi.conditions_subjects`) from the current
working directory at startup, and connects to NATS before building any GUI — if the NATS connection fails,
the app logs an error and exits without opening a window. All local configuration lives in
`toi_config.yaml`; a machine-local override (as in tpg) is `toi.local_config`, default
`~/.config/toi/local_config.yaml`: same structure, only the keys to change, merged key by key (`toi_lib.deep_update`)
— e.g. `toi: {codes_yaml: ~/src/ocm-plans/codes.yaml}` on a development machine.

There is no build step, linter config, or automated test suite wired up (pylint is a listed dependency but
unconfigured). The `test_geometry_*.py` files at the repo root are standalone manual diagnostic scripts for
debugging Qt window-positioning bugs (esp. under Wayland) — run directly with `python3 test_geometry_v3.py`,
not via pytest. There is no CI. Verify changes by launching the app and exercising the affected window(s).

For dead-code checks, run linters ad hoc without adding them to the project: `uvx ruff check --select
F401,F841,F811 .` and `uvx --from vulture python -m vulture . --exclude 'test_geometry_*,PyQtX'` (the plain
`uvx vulture` launcher fails on macOS without `realpath`). Treat vulture's "unused attribute" hits with care:
`ReportWindow.report()` in `obs_gui.py` reads a list of `TOI` attribute names via `eval` and dumps them to
`telemetry.txt`, and `claude_report.py` reads attributes via `getattr`, so string references are real uses.
Assignments to `mousePressEvent`, attributes of `ephem` bodies (`_ra`, `_dec`, `_epoch`, `horizon`), and
window references kept on `self` only to prevent garbage collection are also not dead.

## Architecture

### Entry point and app lifecycle
`toi.py` is the main module (large — the file is a monolith containing most core app/telescope logic plus
the `TOI` class and `main()`). Startup sequence in `run_qt_app()`:
1. Load `toi_config.yaml`.
2. Open a `Messenger` connection to NATS.
3. Build an `Observatory` model from `ocaboxapi` (`observatory_model.load_client_cfg()`), which yields the
   `client_api` (`BaseClientAPI`) used for all subsequent hardware communication.
4. Construct `TOI(...)`, which builds every sub-GUI window, then call `await toi.on_start_app()`.

`main()` runs everything under `qasync` (`qs.run(...)`), so **all GUI code shares one asyncio event loop**
with Qt's event loop — this is the single most important thing to know before touching any GUI or network
code here (see below).

### The async-Qt integration pattern
Almost every stateful window subclasses **both** a Qt widget and `BaseAsyncWidget`
(`base_async_widget.py`), using `metaclass=MetaAsyncWidgetQtWidget` to resolve the diamond metaclass
conflict between Qt and Python's `ABC`. This pattern repeats in `toi.py` (`TOI`), `mnt_gui.py` (`MntGui`),
`obs_gui.py` (`ObsGui`), `instrument_gui.py` (`InstrumentGui`, `InstrumentTab`) and `plan_gui.py` (`PlanGui`).
`BaseAsyncWidget` provides:
- `add_background_task(coro, group=...)` — register a coroutine to run as an `asyncio.Task` once
  `run_background_tasks()` is called (typically from `on_start_app()`). Long-lived polling/monitoring loops
  (mount connection, telemetry, almanac, NATS subscriptions) are registered this way, grouped so they can be
  stopped together (`stop_background_tasks()`), e.g. when switching telescopes or closing a window.
- `run_method_in_background(...)` — the ocabox `asubscribe_*` calls, grouped like the tasks. (The old
  `add_subscription*` / `get_request` / `put_base_request` wrappers had no callers and were removed 2026-11-08;
  the live code talks to hardware through `ocaboxapi` component objects (`aget_*`/`aput_*`/`asubscribe_*`) and
  NATS readers.)
- Every subclass must implement `on_start_app()` (abstract) — this is where a window kicks off its
  background tasks and does async initialization after construction (Qt widgets can't have async `__init__`).

In an ocabox subscription callback read the delivered value with `await self.delivered(event, self.<comp>.aget_<x>)`
(`getattr(event.obj, event.name)`; `event.new` is the parameter's function, not the value); in action handlers use
`aget_*` - the bare sync properties (`self.mount.slewing`) are a bad contract outside a callback (vault: "ocaboxapi Sync
Properties").

**What kills the app (no `sys.excepthook` is installed yet):** an exception escaping a *plain* Qt slot or a Qt
virtual override (`paintEvent`, `QThread`/worker `run`, …) makes PyQt6 call qFatal → `Aborted (core dumped)`.
In an `@qs.asyncSlot` coroutine or a background task it only prints a traceback. A NATS reader whose
`try` wraps the whole `async for` dies silently on its first bad message — put a per-message `try` inside the
loop (see `nats_weather_loop`, `nats_safety_reader`). `tpg` calls `sys.exit()` on bad input, so `TPG_Worker.run`
catches `SystemExit` — without that the whole process silently exits with code 0. `plan_gui.py` has no
`asyncSlot`s, so every plan-window button is a plain slot — wrap new ones in `@plan_action(control=…, row=…)`
(checks telescope / control / selected row, logs exceptions instead of aborting). When inserting OBs into a running plan, shift
`current_i`/`next_i` (see `AddWindow.save_ob`, `loadPlan`). Open crash items are tracked in the knowledge-base
note "TOI Crash Review 2026-10-14".

`BaseWindow` (`base_window.py`) is a much simpler, unrelated base class used by windows that don't need
async behavior (popups, plot/report windows) — it just defers `setGeometry()` until `showEvent` so windows
that are created hidden get positioned correctly once shown.

### GUI window map
Since 2026-10-27 the observation window (`ObsGui`, a `QMainWindow`) is the main window and Mount, Instrument, Sky,
Plan, FITS and Aux are `QDockWidget` panels in it (`ObsGui.dock_panels`, called at the end of the window generation in
`TOI.__init__`): they can be docked, tabbed or floated to another monitor. The layout is saved per machine and screen
setup in `QSettings("OCA", "TOI")` when TOI quits (`quit_toi`), restored at start; "Reset layout" in the ⚙ menu goes
back to `default_layout`. Their `set_initial_geometry` no longer applies (`_geometry` is cleared when docking); popups
(TPG, plots, report) are still free windows. To bring a panel forward use `obsGui.bring_up(widget)` — a widget's own
`show()`/`raise_()` does nothing for its dock.
`TOI` (in `toi.py`) is the top-level widget that owns one instance of each major window/controller:
- `mnt_gui.py` (`MntGui`) — mount control (slew, track, park), uses `BaseAsyncWidget` subscriptions.
- `obs_gui.py` (`ObsGui`) — main observation window. Its operator message box (`msg_e`) is
  filled only from the `journal.toi.<tel>.self.log` subscription, so operator-visible messages go through
  `TOI.update_log(...)` (the old `TOI.msg()` and the commented-out `CzuwakWindow` "watcher" have been removed).
- `instrument_gui.py` (`InstrumentGui`) — instrument control, one tab per science instrument of the telescope
  (2026-10-29): `science_instruments(components)` reads the published `observatory.components` (those flagged
  `scientific`, else every camera/spectrograph except guiders), `instrument_class(name, spec)` picks the tab class from
  `INSTRUMENT_CLASSES`, most specific first: `AndorCamera` (`camera_model` "Andor…", no binning/subraster — the widgets
  exist but are hidden; TOI reads only the binning, Mode / Subraster are disabled "Not used yet"; PAUSE removed 2026-12-01), `CmosCamera` (`camera_kind: cmos`; own settings block: Binning / GAIN / SENSOR TEMP., no READ MODE, Mode, Subraster), `BesoSpectrograph`, then the fallbacks
  `GenericCamera` / `GenericSpectrograph`; all derive from `InstrumentTab` (`detector` = component name, `spec`, `name`
  = tab title). Cameras share `CameraTab` (SCIPROG/PI, exposure rows, Test/Cooler, buttons, running-OB logic, row
  builders `mk_bin_row` / `mk_gain_row` / `mk_temp_row`); each detector kind builds its settings block in
  `mk_settings` (`GenericCamera` = CCD, `AndorCamera` its subclass, `CmosCamera`). Widgets a class lacks (READ MODE
  in CMOS) are checked in toi.py with `hasattr(ccd_tab, ...)`. A new instrument without its own class shows up as generic. The rest of TOI still knows one camera:
  `instGui.ccd_tab` = first camera (a generic `camera` is added if the config has none), `instGui.beso_tab` = first
  spectrograph or None. Camera settings live in the tab, read from its own `spec` by `GenericCamera.load_settings`:
  `gain_names`/`gain_ids`, `rm_names`/`rm_ids` (from `gain_modes`/`readout_modes`, default = `flags: ['default']`),
  `temp_set` (`operation_temperature`), `temp_limits` (`temperature_range`), `defaults` (gain/rm/bin and `temp` =
  operation temperature + upper tolerance: warmer is red); `obstypes`/`modes`/`bins`/`subraster` are class attributes
  (their order is used by index in `plan_gui` and `TOI.ccd_setBin`). The old per-telescope `cfg_inst_*` are gone; toi.py
  reads `self.instGui.ccd_tab.<setting>`. SCIPROG / PI (2026-12-01, `InstrumentTab.mk_program_row`): required for every exposure
  and SNAP (`ccd_startExp` / `ccd_Snap` add ` sciprog=.. pi=..` via `ccd_tab.program_kw()`, None = WARNING); the row
  is at the top, then a line, the detector line and the rest; white until a START / SNAP fails on them, then orange `warn2_bg` following the
  typed text until an exposure starts (`program_tried`); editable combos with the codes of ocm-plans `codes.yaml` (`toi.codes_yaml`, read at start by
  `toi_lib.read_program_codes`), nothing pre-filled (hint "ocm" only in the tooltip); after an exposure
  (`program_used(name)`) a change of OBJECT NAME clears both. Above the form a grey detector line
  (`detector_text`): CCD/CMOS from config `camera_kind` (only source - ASCOM SensorType is mono/colour), `camera_model`,
  and the live `aget_sensorname()` (= FITS INSTRUME) in brackets. Field colours (comment above `GenericCamera.select_row`): grey `field_bg` = shown by TOI,
  not typed (camera state incl. Binning, progress); white `input_bg` = typed / picked by the operator; orange `warn2_bg`
  = missing / wrong after START / SNAP; `warn_soft_bg` = camera set other than default; `moving_bg` = change running.
  N / EXP TIME vs Sequence alternate (`select_row`): the chosen row white, the other grey, empty, label dimmed; code
  that fills the Sequence must check `Select2_r` first (switching clears the fields). An input field must be painted
  `input_bg` explicitly - unpainted, the theme palette gives it the grey `field_bg`. Running exposure (2026-12-01): `TOI.tel_progress_loop` calls
  `ccd_tab.show_ob(TOI.running_ob_block())` every second - the OB text of `status.toi.<tel>.ob` (`ob_program`, whoever
  started it) while `ob_started` and not `ob_done` (and not older than 2 x expected + 10 min); `show_ob` parses it
  (`ObsPlanParser`; only OBJECT / ZERO / DARK / SKYFLAT / DOMEFLAT / SNAP) into TYPE, Sequence, OBJECT, SCIPROG, PI, Test,
  and `set_running(True)` makes them grey and read-only (`ccd_tab.running`), START / SNAP disabled (STOP stays); at the end white again with the values
  kept, Test back to the operator's. Import to manual (plan) and SEARCH do not touch these fields while `running`.
- `plan_gui.py` (`PlanGui`, huge file, ~2000+ lines) — observation plan/queue manager: load/edit/reorder
  observing blocks (OBs), talks to `tpg` (`TelescopePlanGenerator`) and `ctc` (`CycleTimeCalc`, cycle-time
  estimation) external libraries, and to `pyaraucaria.obs_plan.obs_plan_parser`/`ob_validator` for parsing. Moon: an OB still ahead whose target at its planned start (`plan_ut`) is closer to the Moon than the TPG limit (`min_moon_dist` of the OB, else `moon_dist` of the telescope in the tpg config) gets a red Moon icon (`Icons/icon_moon.svg`) in column 0 in every mode, and red "Moon dist" in column 3 (`PlanGui.moon_sep_deg` / `moon_limit`). Altitude: column 0 ⚠ orange below `low_alt`, red above `max_alt` - only warnings, TOI does not skip by altitude since 2026-04 (planrunner checks only `min_alt`); every column-0 symbol has a tooltip (`PlanGui.status_tip`). Load / Save Plan use `PlanGui.plan_file_dialog`: the native (GTK/portal) file dialog parented to the plan window, always starting in `/data/misc/` (`PlanGui.PLAN_DIR`); 2026-11-11 it was a Qt dialog because a parentless native one could stay invisible inside the qasync loop - if that comes back, add `DontUseNativeDialog`; parsing
  and validating OB definitions (see `Plans/*.txt` for the plan file format).
- `sky_gui.py` (`SkyGui`, `SkyView`) — sky-position radar/visualization of telescope pointing.
- `fits_gui.py` (`FitsWindow`, `FFS_Worker`) — FITS viewer; `read_fits_image` (in a thread) takes the first HDU with
  data (`.fits.fz`: PRIMARY empty, data in HDU 1); display "Full resolution" still bins images longer than
  `FULL_DISPLAY_MAX` 4200 px (wg25 CMOS 14208 x 10656 -> bin 4; full imshow took 9 s in the GUI thread) and the
  scale sample is ~1 Mpx (`scale_sample`); FFS on wg25 bin 1 takes ~10 s - see `Misc/TODO_ffs_large_frames.md`. Runs `pyaraucaria.ffs` star-detection stats in a
  separate `QThread` (`FFS_Worker`) so image analysis doesn't block the Qt main thread. The worker passes a
  **transposed** image, so FFS x/y are swapped when drawing (stars: `x, y = zip(*coo)`; lines: x = `y0/y1`).
  `FFS(image, saturation=..., autobin=True)` (2k -> bin 2, 4k -> bin 3; falls back to `FFS(image)` with pyaraucaria
  master, which has no `autobin`). Saturation per telescope in `calc_ffs` (jk15 150000 - its saturation plateau is 155000-185000 depending on the
  frame; others 45000 - ADC limit ~64500, margin for non-linearity). Satellite trails (half-transparent red bands, `_band`, `LINE_BAND_*`)
  from `ffs.lines` (not `spike`, not `bleed` - charge bleeds, median brightness >= 0.8 x saturation, drawn thin like
  spikes with a "bleed trails: N" panel line; saturated bleeds come from `ffs.bleeds` (`mk_bleeds_mask`, saturated
  pixels never vote in find_lines) and are drawn as thin red lines with the saturated stars; find_stars keeps one
  detection per saturated region; mgorski_dev keeps lines >= 200 px, >= 5 sigma (median) and >= 1 sigma (25th percentile) over
  their sides - dense fields are mostly clean; very bright saturated stars can still give a few) are drawn red with a WARNING in the stats panel, diffraction spikes thin; ⚙ → FITS
  display → "Show satellite trails" switches the drawing (QSettings `fits_show_trails`, `fits_show_trails()`; first
  default `toi.show_trails`, on), the warning stays. Menu checkboxes: connect `toggled` - a `lambda checked=False`
  passed to `addAction` does not get the state in PyQt6. FFS runs only for `image_type` (downloader `tic.status.<tel>.download` = IMAGETYP)
  in `FFS_IMAGE_TYPES` = science / snap / focusing (OBJECT, SNAP, FOCUS); flat / zero / dark get no stars or stats (no
  downloader data -> FFS runs). Contrast: ⚙ → "FITS scale" (`FITS_SCALES`, QSettings `fits_scale`,
  `image_limits` on every 4th pixel): median -2/+10 mad_std (default), ZScale, or the old mean +- std. The panel shows FWHM, ellipticity (red > 0.15), shape (not coloured) and "stars used"
  (cpe/ci were dropped). Stars measured by FFS but rejected from the frame FWHM (shape outside 0.55-0.95,
  `STAR_SHAPE_WINDOW`) get no marker (the red squares were dropped 2026-11-12, the orange "suspect" ones earlier); the
  panel line "star shape" counts ok / rejected (`_star_shape_counts`). Saturated stars (peak `ffs.adu` > saturation,
  not measured by FFS) - red circles (`SATURATED_STAR_SIZE` 7). `FFS_Worker` also runs `calc_star_field_stats` (mgorski_dev, ~0.1 s; errors
  ignored): for a `psf_pattern` linear / radial / tangential with strength >= 0.15 (`_pattern_strength`:
  common e, or S x mean e; the FFS test only says "not random", true on almost every frame), whiskers through the stars of the pattern (red for a star with e >= 0.15 `WHISKER_RED_E`, else the muted colour; with no / a weak pattern but the ellipticity warning (median > `ELLIP_WARN` 0.15) only the red ones, no centre; `ffs.pattern_stars`: shape > 0.2, e > 0.05 -
  not the FWHM window, which drops trailed stars) along the major axis, two arms of e x 0.2 x longer image side outside a gap for the star (3 x its FWHM, >= 0.8 % of the side) (`_draw_pattern`; theta is from the transposed image, so the
  direction in the image is (sin t, cos t) and the centre is (psf_centre_y, psf_centre_x)), a cross at the pattern
  centre or an arrow at the frame edge pointing to it; panel line "PSF pattern" (`_pattern_text`, grey "(weak)" below 0.15). A median star e >= 0.4 gives a red "WARNING: trailed stars"
  (`_trailed_text`, `TRAILED_E_MIN`): long trails are measured in pieces (FFS box +-15 px) and often give no pattern. OFP targets: circle size 14,
  alpha 0.85 (no names). Whiskers and targets use the muted colour of the colormap (`FITS_CMAPS` third item,
  `fits_soft_color()`: grey on viridis, dim grey on turbo, cyan on gray); the pointing cross too (same colour and alpha as the targets);
  spikes the overlay colour (gray: yellow, not red). ⚙ → FITS display → "Show PSF
  pattern" / "Show saturated stars" (QSettings `fits_show_pattern`, default on; `fits_show_saturated`, first default `toi.show_sat_stars`); the panel lines stay. `calc_frame_fwhm` is called without `clip`: mgorski_dev takes for the frame FWHM only stars with
  0.55 < shape < 0.95 (fewer than 3 -> NaN, shown as "--", "stars used" says how many), master keeps its clipping.
- `aux_gui.py` (`AuxWindow`) — one window with tabs, in order: Telescope (the active telescope's
  OCA manual pages fetched over HTTP from the intranet, `toi.oca_manual_url`: description `telescope_<tel>` on the
  left, changelog `telescope_<tel>_changelog` on the right, in a splitter), Tasks (shown first; left: the daily checklist from `checklist.yaml`, items in the order of the
  day, `scope: telescope` items ticked per telescope (key `id@tel`) and shown for the active telescope (refreshed in
  `AuxWindow.updateUI`), the others once for the observatory; only who has control ticks (`TOI.checklist_allowed`: telescope items
  need control of the active telescope, observatory items of any; otherwise the usual "U don't have control" warning); ticks shared over NATS `status.toi.oca.self.checklist` and reset with the observers at `toi.observers_reset_ut`
  — `TOI.set_checklist_item` / `checklist_done`; right: observation requests of the active telescope from ocm-plans `requests.json` (`toi.requests_json`, NFS,
  read in a thread every 2 min if its mtime changed; open ones, "closed (30 d)" adds the rest; double click → the GitHub
  issue, "Data (OCADB)" → `ocadb_url`; TOI writes nothing back — status is changed on the GitHub board)), Events (`events_gui.EventsTab`, conditions_overwatch time signals: generator left, active events right; Sun / minutes / UT time / date / observers, `repeat`, secret events in admin mode - observers window), Optical path (`SchematicView`, hidden when the
  telescope has no optical graph), Calibration, Focus, Guider (`guider_gui.GuiderTab`, client of the ocabox-tcs guider service - today jk15 BESO;
  `guider_client.GuiderLink` (`TOI.guider_link`) finds the services on `svc.status.guiding_svc.guider.>`, reads state /
  events / journal / `frame.thumbnail.ready` of the active telescope's guider, fetches the JPEG over HTTP only while the
  tab is visible (`toi.guider_thumbs_url` / `toi.guider_thumbs_root`); commands through `GuiderTab.command()` (needs
  control of the telescope; the service itself checks nothing) as RPC; every command also goes to the operation log
  (`GuiderTab._call` → `op_log`: OPERATOR for a click, TOI RESPONDER for auto guide / Move to fiber steps, refusals
  WARNING) - the service does not record who sent a command (2026-11-13: GUIDE left on all night, author unknown). Operator model (2026-11-11): left click = star
  to guide on (MONITOR only - `lock_at` in GUIDE makes the service drag the old star to the new one), right click =
  a mark only; Move to fiber (GUIDE: `drop_to_reticle`, MONITOR: manual pulses in 150 px chunks, star or mark), Find
  star (MONITOR, `acquire`), Calibrate fiber = mark / Fiber: measured (`refine_reticle`) / Fiber: config; "center"
  instead of "fiber" when the guider measures no fibre hole; service words reticle / anchor shown as fiber / hold
  point. Frame height follows the image aspect (zoom keeps the pixel under the cursor - computed in
  `FrameView.zoom`, the view has NoAnchor); below it slider + entry for exposure (log) / gain / search radius (sent
  when the slider is released or the field is left / Enter, no Apply) and the diagnostics; right column: fibre
  close-up, drift plots, journal. Manual pulses: "Pulse…" opens the Mount pulse window (`mnt_gui.PulseWindow`) in
  guider mode (image px via `GuiderTab.pulse`, step from the list or typed 0.5-200 px; its combo switches back to mount RA/Dec arcsec); manual pulses only
  in MONITOR. The Mount window GUIDING switch shows the real guider state (GUIDE = on, MONITOR / OFF = off; grey
  without a guider) and switched on runs `GuiderTab._auto_guide` (OFF -> MONITOR, Find star if none held, GUIDE;
  on failure a warning and the switch falls back), off = guider OFF (2026-11-13, was MONITOR), one at a time, autorepeat ignored; red banner when guiding pulls the
  star > 20 px; corrections > 1 s in the journal; Focus line vs `toi.guider_focus` (jk15 21950) and FOCUS ADJUST;
  no state for 10 s while running -> "stale"; interface in the vault note "Guider service - NATS interface"),
  Plan Runner, Conditions (combo: FWHM / zero point of all telescopes, drawn like oca_monitor - points plus a smoothed trend;
  drawn only while the tab is shown, refreshed every 30 s when new points came, `TOI.conditions_plot_loop`).
  Pictures (`PicturesTab`, entertainment: `show_file(path, title)` shows any picture; today the picture of the current
  theme from `toi.theme_pictures_dir`, default `/data/misc/style/toi_themes`, matched by name without case/spaces/`_`/`'`;
  read in a thread; a theme change brings it up).
  `TOI` keeps the old names for the tabs: `focusGui` (`FocusTab`), `flatGui` (`CameraCalibration`), `guiderGui`
  (`GuiderTab`), `planrunnerGui` (`PlanrunnerTab`), `conditionsGui` (`ConditionsTab`). The observation window
  has no buttons for these any more; a closed Aux or FITS window is reopened from the ⚙ menu in `ObsGui`. Tabs are pages of a
  `QTabWidget` — never call `show()` on one (it paints over the current tab); use `auxGui.show_tab(page)`.
  Tabs come up by themselves: M3 changing port → Optical path (`m3_update` → `auxGui.m3_moved`), a
  SKYFLAT/DOMEFLAT or FOCUS OB starting → Calibration / Focus (`nats_toi_ob_status_reader` → `auxGui.ob_started`,
  map `AuxWindow.OB_TABS`), a weather_overwatch `FWHM WARNING` / `ZERO POINT WARNING` → Conditions with that plot
  (`reader_ocm_messages` → `auxGui.alert_received`, map `AuxWindow.ALERT_PLOTS`); the first reading after a telescope
  switch never switches.
  Calibration (`CalibrationTab`) has one page per kind of instrument (`camera` → `CameraCalibration`,
  `spectrograph` → `SpectrographCalibration`, still empty); each instrument tab class in `instrument_gui.py`
  declares `calibration = "camera"|"spectrograph"`, and `InstrumentGui.instrument_changed` switches the page.
  `CameraCalibration` shows last evening/morning sky flats and science per filter from the flat_overwatch
  subjects (the master table above: MASTER ZERO / DARK, SKY FLAT (newest, any filter), OBJECT, with column ERA =
  calibration eras of the selected camera's config `zero/dark/sky_flats.era`, as the planrunner writes them to FITS
  ZERO_ERA/DARK_ERA/FLAT_ERA; `InstrumentGui.instrument_changed` passes the tab's `spec` to `auxGui.set_instrument`) (`toi.flat_overwatch_subject` in `toi_config.yaml`, read by `reader_nats_flat_overwatch(item)`),
  with a table above it: age of the last master zero / dark (items `zeros` / `darks`, `{"all": {"last"}}`) and of the
  last object in any filter (`draw_master_table`),
  kept per telescope in `flat_records`; the TPG window's "Evening SKYFLATS" / "Morning SKYFLATS" switches (passed to tpg as
  `skyflats=[sessions]`; evening defaults off once the Sun is below the lower `skyflat.hsun` of the tpg config,
  `TPGWindow._smart_skyflats_checkboxes`; the TPG window opens without control, Generate needs it; "SKYFLATS only" runs only tpg `Initiate` / `MakeTime` / `export` - empty night, so the flat session makros with their WAITs and the start / end makros, `TPG_Worker.run_flats_only`) turn those records into the
  `flat_history` passed to tpg (`TPGWindow._flat_history`). Autofocus fits use `pyaraucaria.focus`. In the Focus tab Recalculate only computes; SET
  (`focus_set_result`) moves the focuser. Autofocus uses a camera (`FocusTab.set_camera`, from the instrument
  window's camera tabs) and its filters from `TOI.instrument_filters` (today the telescope's wheel).
- Focus auto-adjust (in `toi.py`) — every focuser move made by TOI must go through
  `focus_move(tel, pos, source)` (not a bare `aput_move`), because it also publishes the adjust baseline to
  `status.toi.<tel>.focuser.focus_reference`. Adjust target = reference position + Δ`focus_model` since the
  reference was set. See README FAQ "How does FOCUS ADJUST work?" (user manual: README.md, screenshots in Misc/manual/).
- FOCUS OFFSET per M3 port (2026-11-12): switch in the Mount window M3 row (`mntGui.m3FocusOffset_c`, QSettings
  `m3_focus_offset`, default on). After SET M3 from *this* TOI, `TOI.m3_focus_offset` waits until M3 is on the new port
  and moves the focuser by `focus_port_offset[new] - [old]` (`toi_config.yaml` `<tel>.focus_port_offset`, relative;
  jk15 andor 0 / beso -3387, until it is in the global config) through `focus_move` (source `m3_offset`). Other TOIs
  and M3 moves by the planrunner do not move the focus. Filters the same way (2026-11-12): Mount window FILTER row FOCUS
  OFFSET (`FilterAutoOffset_c`, QSettings `filter_focus_offset`) → `TOI.filter_focus_offset`, offsets from the global
  config `filterwheel.filters[].focus_offset` (`nats_cfg[tel]["filter_focus_offset"]`; all 0 today → no move). Open: the
  planrunner (OB `focus_offset=on`) moves the focuser directly without a reference, FOCUS ADJUST would undo it.
  Both offsets wait for the end of an exposure (`TOI.wait_no_exposure`, camerastate 1-4 as FOCUS ADJUST, max 1 h)
  and FOCUS ADJUST skips the telescope while the offset move runs (`focus_offset_moving`).

- Observers of the night (2026-10-27): `observers.yaml` (repo root) lists the people; `obs_gui.ObserversWindow`
  (non-modal; a checkable table with a search field, pre-checked with the last entry, i.e. the previous night,
  checked names sorted to the top; names are ASCII only — they are meant for the FITS `OBSERVER` keyword:
  `toi_lib.is_fits_ascii`/`fits_ascii`, a warning at start for observers.yaml, "Other" refused with the ASCII suggestion)
  publishes the chosen ones on `status.toi.oca.self.observers` (`{"observers", "time" ISO UTC, "by"}`, kept by
  the `status` stream), shown on the button between PING and ⚙. The window pops up by itself when the last entry
  is older than the daily reset at `toi.observers_reset_ut` UT (default 15; `TOI.observers_valid`, `TOI.observers_check_loop`, "Later" snoozes 30 min) and closes on every station once someone
  saves. One list for the whole observatory. "Only this TOI" keeps the choice in the session only
  (`TOI.observers_local`, nothing published; NATS entries then do not override it) — for tests from elsewhere.

NATS subjects TOI publishes (and reads) are all in `toi_subjects.py`, in the new grammar
`<class>.<realm>.<scope>.<element>.<item>` (oca_nats_config#2): `subject(name, tel)`, `toi_publisher(name, tel)` (also
publishes the old `tic.status.<tel>.toi.*` name for `ob` / `status` / `plan`, which oca_monitor and pms/Halina still read)
and `history_reader(name, tel, start=None)` (reads the old subject first, then the new one - no gap after the switch;
`HISTORY_FROM_OLD` can go after a few days). Messages (`tic.status.ocm.messages`) are not moved yet - later, with the
overwatches.

Shared, non-GUI helpers live in `toi_lib.py` (OB/sequence parsing, coordinate/time conversions, almanac,
icon helpers) and are imported with `from toi_lib import *` throughout — check there before adding a
duplicate helper.

### PyQt5→PyQt6 compatibility shim
Code imports Qt classes from `PyQtX` (`from PyQtX import QtWidgets, QtCore`, etc.), never directly from
`PyQt6`. `PyQtX/QtWidgets.py`, `QtGui.py`, `QtCore.py` re-export `PyQt6.*` and patch back in PyQt5-style
enum aliases (e.g. `QFrame.NoFrame`, `QTableWidget.SelectRows`) that PyQt6 moved behind scoped enums. When
adding new Qt code, import through `PyQtX`, and if an old-style unscoped enum constant is missing, add the
alias in the relevant `PyQtX/Qt*.py` file rather than switching that one call site to `PyQt6` directly.

### Configuration
**`toi_config.yaml`** — loaded directly in `toi.py`/GUI modules as `local_cfg`; per-telescope operational
settings (data directories, log file paths, light-controller IPs, NATS host/port, CTC parameters). Telescope
and service configuration published by TIC comes from `observatory_model` (`get_client_configuration()`,
`get_telescopes_configuration()`). The old `settings.py`/`configuration/settings.py`/`config_service.py`
layer (`OCA_ADDRESS_DICT` with `sim.*` addresses) was removed together with `pery_gui.py`, its only user.

### External/private dependencies
`pyaraucaria`, `ocabox`, `ocabox-common`, `ctc`, and `tpg` (the last two imported as `ctc`/`tpg` packages)
are pulled from `araucaria-project` GitHub repos per `pyproject.toml` (`[tool.uv.sources]`) — their source isn't in this repo. When code behaves unexpectedly at the boundary with
`ocaboxapi`, `obcom`, `pyaraucaria`, `tpg`, or `ctc`, check the installed package version/source rather
than assuming the logic lives here.
