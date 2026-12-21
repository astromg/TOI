# TODO: binning w OB i w TOI (2026-12-21)

## 1. Najważniejsze: `bin` w ob_validatorze (pyaraucaria)

`pyaraucaria.ob_validator.ObsValidator` nie zna słowa `bin`: `schemas/base_schema.yaml` nie ma tego klucza i ma
`additionalProperties: true`, więc każde `klucz=wartość` przechodzi bez sprawdzenia. Sprawdzone 2026-12-21
(base_schema + base_rules.yaml, jak w TOI / plan_gui): `bin=4x4`, `bin=2x2`, `bin=4` i nawet `foo=bar` -> valid.

Do zrobienia: dodać `bin` do schematu (format, np. `^\d+x\d+$`, dozwolone wartości - najlepiej zależnie od kamery,
jak `allowed_filters`), żeby błędny binning był odrzucany już przy walidacji planu.

## 2. Potem: binning w TOI dla różnych kamer

Binning ustawia się tylko przyciskiem Set w zakładce kamery (`TOI.ccd_setBin`, toi.py), lista
`CameraTab.bins = ["1x1", "2x2", "1x2", "2x1"]` (instrument_gui.py) - wspólna dla wszystkich kamer, kolejność
używana po indeksie w `ccd_setBin` i `plan_gui`. Nie ma 4x4, a wg25 (CMOS IMX411) robi klatki bin 4.

Do zrobienia: lista binningów per klasa kamery (np. `CmosCamera` z 4x4), `ccd_setBin` po wartości zamiast po
indeksie, i binning z OB, gdy validator go obsłuży.
