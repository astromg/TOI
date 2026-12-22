# TODO: usunąć obejście dla `last_shoot.fits` na wg25 (2026-12-22)

**Problem (po stronie downloadera OFP):** `/data/fits/wg25-cmos/last_shoot.fits` nie jest przestawiany od 2026-12-03,
wskazuje na nieistniejący `focus/000002/wg25m_1378_53574.fits.fz`. Nowe klatki zapisują się poprawnie
(`raw/1397/wg25m_1397_21370.fits.fz`), wiadomość `tic.status.wg25.download` przychodzi. Przyczyna nieznana.

**Obejście w TOI:** `find_last_fits` (`fits_gui.py`), wołane z `TOI.new_fits` (`toi.py`): gdy link jest zerwany albo
wskazuje inny plik niż wiadomość downloadera, plik z wiadomości (`raw_file_name`) szukany w `raw/`. Klatki, które nie
trafiają do `raw/` (SNAP, FOCUS), nadal się nie pokażą.

**Kiedy usunąć:** gdy po nowej ekspozycji na wg25 `ls -lL /data/fits/wg25-cmos/last_shoot.fits` pokazuje tę klatkę.

**Co zrobić:** usunąć `find_last_fits` i jego import w `toi.py`; w `new_fits` wrócić do
`os.path.realpath(self.cfg_tel_directory + "last_shoot.fits")` ze sprawdzeniem `os.path.isfile`; usunąć ten plik.
