# TODO: FFS na dużych klatkach (wg25) — ~10 s na klatkę

Stan 2026-12-21. Do zrobienia później, na razie FFS liczy się w wątku (`FFS_Worker`) i nie blokuje GUI,
tylko FWHM / gwiazdy pojawiają się ~10 s po obrazie.

## Dane

- wg25 CMOS (IMX411): 14208 x 10656 = 151 Mpx, uint16 (303 MB w pamięci), w archiwum `.fits.fz`
  (`/work/vela/oca/fits/wg25-cmos/raw/<noc>/`), ~90 MB. Bin 4 (3552 x 2664) - bez problemu (FFS 0.9 s).
- Test: `wg25m_1390_59618.fits.fz` (NGC253-NW, 200 s, bin 1), pyaraucaria `3b41b52`:
  `FFS(..., autobin=True)` -> bin 10, `calc_frame_fwhm` 9.7 s, peak ~2 GB RAM, 773 gwiazdy, FWHM klatki 17.7 px.

## Dlaczego tak długo mimo autobin

autobin binuje tylko obraz do tła / linii / detekcji, a maski zostają w pełnej rozdzielczości (151 Mpx bool),
więc koszt rośnie z liczbą pikseli oryginału. Profil `calc_frame_fwhm` (cProfile):

| funkcja (pyaraucaria/ffs.py)          | czas   | uwagi                                                         |
|---------------------------------------|--------|---------------------------------------------------------------|
| `bad_mask()` x14                      | 3.3 s  | OR wszystkich masek na pełnym obrazie, od nowa przy każdym kroku |
| `to_binned_mask()` x11                | 1.4 s  | bin 10 = 100 ORów podsiatek pełnej maski, za każdym razem od nowa |
| `mk_stats`                            | 1.7 s  | statystyki z pełnego obrazu                                   |
| `mk_threshold/ring/cosmics/bleeds_mask` | ~1 s każda | na pełnym obrazie                                        |
| `bin_image`                           | 0.9 s  | 100 dodawań podsiatek w float64                               |
| wykrywanie + pomiar gwiazd            | ~1.5 s | właściwa robota                                               |

## Możliwe poprawki

1. **pyaraucaria (właściwe miejsce, przyspieszy też jk15):**
   - cache `bad_mask(exclude)` i jej wersji zbinowanej (unieważniany przy dodaniu / zmianie maski) — ~4.5 s mniej;
   - `bin_image` w float32 (albo reshape + mean z dtype=float32);
   - maski progowe / statystyki na obrazie zbinowanym tam, gdzie pełna rozdzielczość nie jest potrzebna.
2. **TOI, doraźnie:** w `FFS_Worker` zbinować obraz wg25 2x2 przed FFS (4x mniej pikseli, ~2.5-3 s; FWHM 17.7 px
   -> ~9 px, nic nie tracimy), wyniki (coo, fwhm, linie, wzór kątów) przeliczyć x2 z powrotem.

## Inne uwagi z tego samego testu

- saturacja: wg25 dostaje domyślne 45000 (`FitsWindow.calc_ffs`), sensor 16-bit (max 65535) — dać własny próg
  po sprawdzeniu liniowości.
- Zrobione 2026-12-21: `read_fits_image` czyta `.fz` (pierwszy HDU z danymi); wyświetlanie "full" binuje obrazy
  o boku > `FULL_DISPLAY_MAX` (4200) — imshow wg25 w wątku GUI 9.1 s -> 0.27 s.
