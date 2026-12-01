#!/usr/bin/env python3

import asyncio
import logging
import qasync as qs
from PyQtX.QtCore import Qt
from PyQtX.QtWidgets import QWidget, QLabel,QCheckBox, QRadioButton, QLineEdit, QTabWidget, QPushButton, QGridLayout, QComboBox, QProgressBar, QFrame
from qasync import QEventLoop
from base_async_widget import MetaAsyncWidgetQtWidget, BaseAsyncWidget
from base_window import BaseWindow
from optics_gui import OpticsPanel
from toi_theme import theme
from toi_lib import program_code_ok
from pyaraucaria.obs_plan.obs_plan_parser import ObsPlanParser

class InstrumentGui(BaseWindow, BaseAsyncWidget, metaclass=MetaAsyncWidgetQtWidget):

      def __init__(self, parent, loop: QEventLoop = None, client_api=None):
          BaseWindow.__init__(self)
          BaseAsyncWidget.__init__(self, loop=loop, client_api=client_api)

          self.parent = parent
          self.setStyleSheet("font-size: 11pt;")
          self.set_initial_geometry(
              self.parent.instrument_geometry[0],
              self.parent.instrument_geometry[1],
              self.parent.instrument_geometry[2],
              self.parent.instrument_geometry[3]
          )
          self.updateUI()
          self.show()
          self.raise_()
          theme.on_change(self.paint_tabs)

      def updateUI(self):

          tmp = ""
          if self.parent.active_tel != None:
              tmp = self.parent.active_tel
          txt = tmp + " Instrument Manual Control"
          self.setWindowTitle(txt)

          tmp=QWidget()
          try: tmp.setLayout(self.layout)
          except: pass

          self.layout = QGridLayout()
          self.setLayout(self.layout)

          self.tab=QTabWidget()

          # zakladka na kazdy instrument naukowy teleskopu z opublikowanej konfiguracji, klasa wg instrument_class
          components = {}
          if self.parent.active_tel != None:
              published = self.parent.observatory_model.get_telescopes_configuration().get(self.parent.active_tel, {})
              components = (published.get("observatory") or {}).get("components") or {}
          for name, spec in science_instruments(components):
              cls = instrument_class(name, spec)
              self.add_instrument(cls(self.parent, name, spec, loop=self.parent.loop, client_api=self.parent.client_api))

          # reszta TOI zna jedna kamere (ccd_tab) i jeden spektrograf (beso_tab) - pierwsze z listy; bez kamery
          # w konfiguracji i tak jest generyczna "camera", bo ccd_tab jest uzywane w wielu miejscach
          pages = [self.tab.widget(i) for i in range(self.tab.count())]
          cameras = [p for p in pages if p.calibration == "camera"]
          spectrographs = [p for p in pages if p.calibration == "spectrograph"]
          if not cameras:
              cameras = [GenericCamera(self.parent, "camera", {}, loop=self.parent.loop, client_api=self.parent.client_api)]
              self.add_instrument(cameras[0])
          self.ccd_tab = cameras[0]
          self.beso_tab = spectrographs[0] if spectrographs else None
          # typ detektora: sensor czytany z kamery (raz, w tle - niepodlaczona kamera nie blokuje okna)
          for page in pages + ([] if cameras[0] in pages else [cameras[0]]):
              if page.calibration == "camera":
                  asyncio.ensure_future(page.read_sensor(self.parent.active_tel))



          self.layout.addWidget(self.tab,0,0)
          # autofocus mierzy kamera: domyslnie pierwsza kamera teleskopu, nawet gdy otwarty jest spektrograf
          self.parent.auxGui.focus.set_camera(self.ccd_tab.name)
          self.tab.currentChanged.connect(self.instrument_changed)
          self.instrument_changed()

          del tmp
          self.parent.telescope_switch_status["instGui"] = True


      def instrument_changed(self):
          # zakladka Calibration w oknie aux idzie za wybranym tu instrumentem
          page = self.tab.currentWidget()
          self.parent.auxGui.set_instrument(page.calibration, page.name, page.spec)

      def add_instrument(self, page):
          # tytul zakladki to dioda stanu i nazwa; dopoki nic nie wiemy - szary
          self.tab.addTab(page, f"\u25CF {page.name}")
          self.set_connected(page, "muted_fg")

      def set_connected(self, page, color_key):
          # dioda na zakladce: klucz toi_theme (ok_fg / bad_fg / muted_fg), zapamietany na zmiane motywu
          page.tab_color = color_key
          self.tab.tabBar().setTabTextColor(self.tab.indexOf(page), theme.qcolor(color_key))

      def paint_tabs(self):
          for i in range(self.tab.count()):
              page = self.tab.widget(i)
              self.set_connected(page, getattr(page, "tab_color", "muted_fg"))

      async def on_start_app(self):
          await self.run_background_tasks()

      @qs.asyncClose
      async def closeEvent(self, event):
          await self.stop_background_tasks()
          await self.stop_background_methods()
          super().closeEvent(event)


# ############### INSTRUMENTY ##########################
# Zakladka okna instrumentow na kazdy instrument naukowy teleskopu. Klasa wg konfiguracji (instrument_class):
# wlasna klasa instrumentu (Andor, BESO), a jak jej nie ma - generyczna dla rodzaju (kamera, kamera CMOS, spektrograf).

class InstrumentTab(BaseWindow, BaseAsyncWidget, metaclass=MetaAsyncWidgetQtWidget):
    """One instrument of the telescope: ``detector`` is its component name, ``spec`` its published configuration."""
    calibration = None    # strona zakladki Calibration w aux_gui: "camera" / "spectrograph"

    def __init__(self, parent, detector, spec, loop: QEventLoop = None, client_api=None):
        BaseWindow.__init__(self)
        BaseAsyncWidget.__init__(self, loop=loop, client_api=client_api)

        self.parent = parent
        self.detector = detector
        self.spec = spec or {}
        self.running = False      # trwa ekspozycja z OB tego teleskopu: pola pokazuja ja, szare, bez edycji
        self.name = self.title()
        self.load_settings()
        self.mkUI()

    def load_settings(self):
        # ustawienia instrumentu z jego konfiguracji (self.spec), przed mkUI
        pass

    def title(self):
        # nazwa na zakladce: display.label z konfiguracji albo nazwa komponentu
        return (self.spec.get("display") or {}).get("label") or self.detector.upper()

    # ---- typ detektora: CCD / CMOS tylko z konfiguracji ocabox (camera_kind; ASCOM SensorType to mono / kolor,
    # nie CCD / CMOS), model z camera_model, sensor (= FITS INSTRUME) czytany z kamery
    DETECTOR_TIP = ("Detector type from the ocabox configuration (camera_kind, camera_model);\n"
                    "sensor in brackets read from the camera (FITS INSTRUME).")

    def detector_text(self, sensor=None):
        if self.calibration == "camera":
            kind = str(self.spec.get("camera_kind") or "ccd").upper()
        else:
            kind = "SPECTROGRAPH"
        txt = " \u00b7 ".join(str(p) for p in (kind, self.spec.get("camera_model")) if p)
        return f"{txt} ({sensor})" if sensor else txt

    def mk_detector_label(self):
        self.detector_l = QLabel(self.detector_text())
        self.detector_l.setToolTip(self.DETECTOR_TIP)
        theme.paint(self.detector_l, fg="dim_fg")
        return self.detector_l

    async def read_sensor(self, tel):
        try:
            camera = self.parent.observatory_model.get_telescope(tel).get_camera(id=self.detector)
            sensor = await asyncio.wait_for(camera.aget_sensorname(), 10)
            if sensor and tel == self.parent.active_tel:
                self.detector_l.setText(self.detector_text(sensor))
        except Exception as e:
            logging.getLogger(__name__).info(f'TOI instrument: {tel} {self.detector} sensor name not read: {e!r}')

    # ---- SCIPROG / PI: wymagane w kazdej ekspozycji; puste / zle = pomaranczowe dopiero po probie START / SNAP (jak
    # EXP TIME), potem kolor idzie za wpisywanym tekstem az do udanej ekspozycji. Nic sie nie wpisuje
    # samo (podpowiedz tylko w tooltipie), a po ekspozycji zmiana nazwy obiektu czysci oba pola - nowy obiekt, nowa
    # swiadoma decyzja
    PROGRAM_TIPS = {
        "sciprog": "Science program (FITS SCIPROG) - required, e.g. ocm; cal for calibrations.\n"
                   "Codes of ocm-plans (codes.yaml) in the list, or type one (no spaces, ASCII).\n"
                   "Cleared when the object name changes after an exposure.",
        "pi": "PI of the program (FITS PI) - required, e.g. ocm.\n"
              "Codes of ocm-plans (codes.yaml) in the list, or type one (no spaces, ASCII).\n"
              "Cleared when the object name changes after an exposure.",
    }

    def mk_program_row(self, grid, w, object_field):
        self.program_object = None       # nazwa obiektu, z ktora SCIPROG / PI poszly do ostatniej ekspozycji
        self.program_tried = False       # byla proba START / SNAP z brakujacym polem - od tej pory pola sa kolorowane
        codes = getattr(self.parent, "program_codes", None) or {}
        self.inst_sciprog_l, self.inst_pi_l = QLabel("SCIPROG:"), QLabel("PI:")
        self.inst_sciprog_e, self.inst_pi_e = QComboBox(), QComboBox()
        for combo, key in ((self.inst_sciprog_e, "sciprog"), (self.inst_pi_e, "pi")):
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            combo.addItems(codes.get(key) or [])
            combo.setCurrentIndex(-1)
            combo.setEditText("")
            combo.setToolTip(self.PROGRAM_TIPS[key])
            combo.currentTextChanged.connect(self.program_edited)
        self.inst_sciprog_l.setToolTip(self.PROGRAM_TIPS["sciprog"])
        self.inst_pi_l.setToolTip(self.PROGRAM_TIPS["pi"])
        grid.addWidget(self.inst_sciprog_l, w, 0)
        grid.addWidget(self.inst_sciprog_e, w, 1)
        grid.addWidget(self.inst_pi_l, w, 2)
        grid.addWidget(self.inst_pi_e, w, 3)
        object_field.textChanged.connect(self.object_changed)
        self.paint_program()

    def object_changed(self, name):
        # czysci tylko po ekspozycji - SCIPROG / PI wpisane przed nazwa zostaja
        if self.program_object is not None and name.strip() != self.program_object:
            self.program_object = None
            self.inst_sciprog_e.setEditText("")
            self.inst_pi_e.setEditText("")

    def paint_program(self):
        """Biale, a po nieudanej probie START / SNAP pomaranczowe pole puste / zle; zwraca, czy oba sa dobre."""
        ok = True
        for combo in (self.inst_sciprog_e, self.inst_pi_e):
            good = program_code_ok(combo.currentText().strip())
            if self.running:
                theme.paint(combo, bg="field_bg")
            else:
                theme.paint(combo, bg="warn2_bg" if self.program_tried and not good else "input_bg")
            ok = ok and good
        return ok

    def program_edited(self, *args):
        self.paint_program()

    def program_kw(self):
        """' sciprog=.. pi=..' do OB albo None, gdy pole puste / zle (wtedy robi sie pomaranczowe)."""
        self.program_tried = not all(program_code_ok(c.currentText().strip())
                                     for c in (self.inst_sciprog_e, self.inst_pi_e))
        if not self.paint_program():
            return None
        return f" sciprog={self.inst_sciprog_e.currentText().strip()} pi={self.inst_pi_e.currentText().strip()}"

    def program_used(self, name):
        """Ekspozycja z obiektem ``name`` ruszyla: zmiana nazwy od teraz czysci SCIPROG / PI."""
        self.program_object = name.strip()
        self.program_tried = False

    async def on_start_app(self):
        await self.run_background_tasks()

    @qs.asyncClose
    async def closeEvent(self, event):
        await self.stop_background_tasks()
        await self.stop_background_methods()
        super().closeEvent(event)


class GenericSpectrograph(InstrumentTab):
    calibration = "spectrograph"
    note = "No control from TOI yet"

    # =================== OKNO GLOWNE ====================================
    def mkUI(self):

        grid = QGridLayout()

        w = 0
        self.info1_l = QLabel(f"{self.name} spectrograph manual control")
        self.info1_l.setStyleSheet("""font-size: 22px;font-weight: bold;""")
        grid.addWidget(self.info1_l, w, 0)
        w = w + 1
        self.info2_l = QLabel(self.note)
        grid.addWidget(self.info2_l, w, 0)
        w = w + 1
        grid.addWidget(self.mk_detector_label(), w, 0)
        w = w + 1
        grid.setRowMinimumHeight(w, 12)  # air between the instrument's controls and its optical path
        w = w + 1
        self.optics_p = OpticsPanel(self.parent, self.parent.optics_model, self.detector)
        grid.addWidget(self.optics_p, w, 0)
        grid.setRowStretch(w + 1, 1)  # spare height below, the panel keeps its own

        self.setLayout(grid)


class BesoSpectrograph(GenericSpectrograph):
    note = "Let's be clear: No control here"

    def title(self):
        return "BESO"


def config_modes(modes, label):
    """``gain_modes`` / ``readout_modes`` of a camera's configuration → (names shown, ids to put, default name);
    the default is the mode with ``flags: ['default']``. Empty lists without the modes in the configuration."""
    if not modes:
        return [], [], None
    ids = sorted(modes.keys())
    names = [label(modes[i]) for i in ids]
    default = next((n for i, n in zip(ids, names) if 'default' in (modes[i].get('flags') or [])), None)
    return names, ids, default


class CameraTab(InstrumentTab):
      """Wspolna czesc zakladek kamer: SCIPROG / PI, ekspozycja (obiekt, typ, N / EXP TIME albo Sequence, postep),
      Test / Cooler, SNAP / STOP / START i sciezka optyczna. Blok ustawien kamery (binning, gain, ...) - w klasie
      rodzaju detektora (``mk_settings``): CCD (GenericCamera, AndorCamera) i CMOS (CmosCamera) maja inny zestaw.
      Reszta TOI czyta pola przez instGui.ccd_tab; pola, ktorych dana klasa nie ma (np. READ MODE w CMOS), toi.py
      sprawdza przez hasattr."""
      calibration = "camera"
      temp_label = "CCD TEMP.:"
      obstypes = ["Science", "Zero", "Dark", "Sky Flat", "Dome Flat"]   # kolejnosc uzywana w plan_gui (indeksy)
      bins = ["1x1", "2x2", "1x2", "2x1"]                               # kolejnosc uzywana w TOI.ccd_setBin
      temp_limits = (-81, 20)          # deg C, dozwolone ustawienie, gdy konfiguracja nie ma temperature_range
      temp_warn = -58                  # deg C, cieplej = czerwono, gdy konfiguracja nie ma operation_temperature

      def load_settings(self):
          """Gain / read modes and temperatures from this camera's configuration (TIC publishes it)."""
          spec = self.spec
          self.gain_names, self.gain_ids, gain_default = config_modes(
              spec.get("gain_modes"), lambda m: f'{m.get("gain", "--")} ({m["name"]})')
          # tryby odczytu: puste listy, gdy konfiguracja ich nie ma (CMOS) - telemetria i toi.py czytaja atrybuty
          self.rm_names, self.rm_ids, rm_default = config_modes(spec.get("readout_modes"), lambda m: m["name"])
          self.temp_set = spec.get("operation_temperature")      # podpowiedz w polu SET
          rng = spec.get("temperature_range") or {}
          self.temp_limits = (rng.get("min", self.temp_limits[0]), rng.get("max", self.temp_limits[1]))
          temp_warn = self.temp_warn
          if self.temp_set is not None:
              # cieplej niz operation_temperature + gorna tolerancja = czerwono
              temp_warn = float(self.temp_set) + float((spec.get("temperature_tolerance") or [0, 0])[1])
          # wartosci domyslne: inna ustawiona w kamerze podswietla pole na zolto (None = bez podswietlania)
          self.defaults = {"gain": gain_default, "rm": rm_default, "bin": self.bins[0], "temp": temp_warn}

      def ObsTypeChanged(self):
          if self.inst_Obtype_s.currentIndex()==0:
              self.inst_object_e.setText("")
          elif self.inst_Obtype_s.currentIndex()==1:
              self.inst_object_e.setText("zero")
              self.inst_Dit_e.setText("0")
          elif self.inst_Obtype_s.currentIndex()==2:
              self.inst_object_e.setText("dark")
          elif self.inst_Obtype_s.currentIndex()==3:
              self.inst_object_e.setText("skyflat")
          elif self.inst_Obtype_s.currentIndex()==4:
              self.inst_object_e.setText("domeflat")
          else: pass                                  # nie ma Focusa bo nie da sie go zrobic w tym oknie

      # Kolory pol (jednakowo w calym oknie):
      #   szare (field_bg)  - wartosc pokazywana przez TOI, nie do wpisywania (stan kamery, postep)
      #   biale (input_bg)  - do wpisania / wyboru przez operatora
      #   pomaranczowe (warn2_bg) - brak / zla wartosc po probie START / SNAP
      #   zolte (warn_soft_bg) - kamera ustawiona inaczej niz domyslnie; niebieskie (moving_bg) - zmiana w toku
      # Pole do wpisywania trzeba pomalowac jawnie (input_bg): bez tego paleta motywu daje mu tlo field_bg, czyli
      # wyglada jak tylko do odczytu. Listy wyboru (TYPE, Set ...) zostaja w kolorach palety, edytowalne (SCIPROG/PI) biale.
      # Wiersze N / EXP TIME i Sequence na zmiane: wybrany bialy, drugi szary, pusty i z przygaszonym opisem
      # (klikniecie w szary go wybiera).
      def select_row(self, single):
          """single: wiersz N / EXP TIME, inaczej Sequence; drugi wiersz czysci i wyszarza."""
          unused = (self.inst_Seq_e,) if single else (self.inst_Ndit_e, self.inst_Dit_e)
          for field in unused:
              field.setText("")
          self.paint_rows()

      def paint_rows(self):
          single = self.Select1_r.isChecked()
          active = (self.inst_Ndit_e, self.inst_Dit_e) if single else (self.inst_Seq_e,)
          unused = (self.inst_Seq_e,) if single else (self.inst_Ndit_e, self.inst_Dit_e)
          for field in unused:
              theme.paint(field, bg="field_bg")
          for field in active:
              theme.paint(field, bg="field_bg" if self.running else "input_bg")
          for label in (self.inst_Ndit_l, self.inst_Dit_l):
              theme.paint(label, fg=None if single else "dim_fg")
          theme.paint(self.inst_Seq_l, fg="dim_fg" if single else None)

      def Select(self):
          self.select_row(self.Select1_r.isChecked())

      @staticmethod
      def _click_select(widget, event, select):
          """mousePressEvent pola N / EXP / Sequence (wirtualna Qt - wyjatek stad zamknalby TOI): wybor wiersza, potem
          zwykla obsluga klikniecia QLineEdit"""
          try:
              select(event)
          except Exception as e:
              logging.getLogger(__name__).warning(f'TOI instrument: field select: {e!r}')
          QLineEdit.mousePressEvent(widget, event)

      def Select1(self,tmp):
          # wybrany juz wiersz: bez czyszczenia i przemalowania (pomaranczowe po START zostaje do poprawki);
          # w trakcie ekspozycji klikniecie nic nie przelacza
          if not self.running and not self.Select1_r.isChecked():
              self.Select1_r.setChecked(True)

      def Select2(self,tmp):
          if not self.running and not self.Select2_r.isChecked():
              self.Select2_r.setChecked(True)

      # ---- ekspozycja z OB tego teleskopu (status.toi.<tel>.ob, publikuje TOI, ktory uruchomil planrunner - takze
      # inny niz ten): pola pokazuja jej ustawienia na szarym tle i nie da sie ich zmienic; po koncu znow biale,
      # z wartosciami ostatniej ekspozycji - do poprawienia i START albo do uruchomienia planu
      OB_TYPES = {"OBJECT": 0, "ZERO": 1, "DARK": 2, "SKYFLAT": 3, "DOMEFLAT": 4, "SNAP": 0}   # indeksy obstypes

      def show_ob(self, block):
          """``block``: tekst OB z ekspozycja trwajaca na tym teleskopie, albo None (nic nie trwa). Wolane co sekunde -
          zmiana tylko, gdy przyszedl inny OB."""
          if block == getattr(self, "shown_ob", None):
              return
          self.shown_ob = block
          sub = None
          if block:
              try:
                  sub = ObsPlanParser.convert_from_string(block)["subcommands"][0]
              except Exception as e:
                  logging.getLogger(__name__).info(f'TOI instrument: running OB not parsed {block!r}: {e!r}')
              if sub and sub.get("command_name") not in self.OB_TYPES:
                  sub = None          # WAIT, STOP, FOCUS... - nie ekspozycja z tego okna
          if sub is None:
              self.set_running(False)
              return
          kw = sub.get("kwargs") or {}
          args = sub.get("args") or []
          self.set_running(False)     # wpisy ponizej jak przy zwyklej edycji (przelaczenie wiersza, czyszczenie)
          self.inst_Obtype_s.setCurrentIndex(self.OB_TYPES[sub["command_name"]])
          self.Select2_r.setChecked(True)
          self.inst_Seq_e.setText(str(kw.get("seq", "")))
          name = str(args[0]) if args else ""
          self.inst_object_e.setText(name)            # najpierw nazwa - jej zmiana czysci SCIPROG / PI
          self.inst_sciprog_e.setEditText(str(kw.get("sciprog", "")))
          self.inst_pi_e.setEditText(str(kw.get("pi", "")))
          self.program_used(name)
          if not hasattr(self, "test_before"):
              self.test_before = self.test_c.isChecked()     # przelacznik operatora wraca po ekspozycji
          self.test_c.setChecked(str(kw.get("test", "0")).lower() in ("1", "true", "on", "yes"))
          self.set_running(True)

      def set_running(self, on):
          if on == self.running:
              return
          self.running = on
          for field in (self.inst_object_e, self.inst_Ndit_e, self.inst_Dit_e, self.inst_Seq_e):
              field.setReadOnly(on)
          # START / SNAP tez - nowa ekspozycja nie wchodzi w trwajaca (STOP zostaje)
          for widget in (self.inst_sciprog_e, self.inst_pi_e, self.inst_Obtype_s, self.Select1_r, self.Select2_r,
                         self.test_c, self.inst_Start_p, self.inst_Snap_p):
              widget.setEnabled(not on)
          for button in (self.inst_Start_p, self.inst_Snap_p):
              button.setToolTip("Exposure running - wait for its end or STOP it." if on else "")
          tip = "Exposure running - its settings (read from the running OB)." if on else ""
          for widget in (self.inst_object_e, self.inst_Ndit_e, self.inst_Dit_e, self.inst_Seq_e, self.inst_Obtype_s):
              widget.setToolTip(tip)
          theme.paint(self.inst_object_e, bg="field_bg" if on else "input_bg")
          self.paint_rows()
          self.paint_program()
          if not on and hasattr(self, "test_before"):
              self.test_c.setChecked(self.test_before)
              del self.test_before

        # =================== OKNO GLOWNE ====================================
      def mkUI(self):

          grid = QGridLayout()
          w=0

          # na gorze SCIPROG / PI (program calej serii), pod kreska typ detektora i ustawienia ekspozycji / kamery
          self.inst_object_e=QLineEdit()
          theme.paint(self.inst_object_e, bg="input_bg")   # nie malowane pole bierze z palety motywu szare tlo
          self.mk_program_row(grid, w, self.inst_object_e)
          w=w+1
          line = QFrame()
          line.setFrameShape(QFrame.Shape.HLine)
          line.setFrameShadow(QFrame.Shadow.Sunken)
          grid.addWidget(line, w, 0, 1, 5)
          w=w+1
          grid.addWidget(self.mk_detector_label(), w, 0, 1, 4)
          w=w+1

          self.inst_object_l=QLabel("OBJECT NAME:")

          self.inst_Obtype_l=QLabel("TYPE:")
          self.inst_Obtype_s=QComboBox()
          self.inst_Obtype_s.addItems(self.obstypes)
          self.inst_Obtype_s.currentIndexChanged.connect(self.ObsTypeChanged)
          
          grid.addWidget(self.inst_object_l, w,0)
          grid.addWidget(self.inst_object_e, w,1)
          grid.addWidget(self.inst_Obtype_l, w,2)
          grid.addWidget(self.inst_Obtype_s, w,3)

          w=w+1
          self.inst_Ndit_l=QLabel("N:")
          self.inst_Ndit_e=QLineEdit()
          self.inst_Dit_l=QLabel("EXP TIME [s]:")
          self.inst_Dit_e=QLineEdit()
          self.Select1_r = QRadioButton("")
          self.Select1_r.setChecked(True)
          self.Select1_r.toggled.connect(self.Select)
          # klikniecie w pole wybiera wiersz (radio) i dalej dziala jak zwykle (kursor w tekscie) - samo podmienione
          # mousePressEvent zjadalo klikniecie i nie dalo sie ustawic kursora
          self.inst_Ndit_e.mousePressEvent = lambda e, w=self.inst_Ndit_e: self._click_select(w, e, self.Select1)
          self.inst_Dit_e.mousePressEvent = lambda e, w=self.inst_Dit_e: self._click_select(w, e, self.Select1)

          grid.addWidget(self.inst_Ndit_l, w,0)
          grid.addWidget(self.inst_Ndit_e, w,1)
          grid.addWidget(self.inst_Dit_l, w,2)
          grid.addWidget(self.inst_Dit_e, w,3)
          grid.addWidget(self.Select1_r, w, 4)

          w=w+1
          self.inst_Seq_l=QLabel("Sequence:")
          self.inst_Seq_e=QLineEdit()
          self.Select2_r = QRadioButton("")
          self.Select2_r.toggled.connect(self.Select)
          self.inst_Seq_e.mousePressEvent = lambda e, w=self.inst_Seq_e: self._click_select(w, e, self.Select2)

          grid.addWidget(self.inst_Seq_l, w,0)
          grid.addWidget(self.inst_Seq_e, w,1,1,3)
          grid.addWidget(self.Select2_r, w, 4)
          self.select_row(True)

          w=w+1
          self.inst_NditProg_n=QProgressBar(self)
          theme.paint(self.inst_NditProg_n, bg="field_bg")
          self.inst_NditProg_n.setValue(0)
          self.inst_NditProg_n.setFormat("0/1")


          self.inst_DitProg_n=QProgressBar(self)
          theme.paint(self.inst_DitProg_n, bg="field_bg")

          grid.addWidget(self.inst_NditProg_n, w,0,1,2)
          grid.addWidget(self.inst_DitProg_n, w,2,1,2)

          w=w+1
          w = self.mk_settings(grid, w)

          self.test_c = QCheckBox("Test")
          self.test_c.setChecked(False)
          self.test_c.setLayoutDirection(Qt.LeftToRight)
          theme.paint(self.test_c, extra="QCheckBox::indicator:checked {image: url(ICONS/ToggleOnOrange.png)}::indicator:unchecked {image: url(ICONS/ToggleOffGreen.png)}")

          self.cooler_c = QCheckBox("Cooler")
          self.cooler_c.setChecked(False)
          self.cooler_c.setLayoutDirection(Qt.RightToLeft)
          theme.paint(self.cooler_c, extra="QCheckBox::indicator:checked {image: url(ICONS/SwitchOn.png)}::indicator:unchecked {image: url(ICONS/SwitchOff.png)}")
          self.cooler_c.clicked.connect(self.parent.ccd_coolerOnOf)

          grid.addWidget(self.test_c, w, 0)
          grid.addWidget(self.cooler_c, w,3)

          w=w+1          
          
          self.inst_Snap_p=QPushButton('SNAP')
          self.inst_Snap_p.clicked.connect(self.parent.ccd_Snap)
          self.inst_Stop_p=QPushButton('STOP')
          self.inst_Stop_p.clicked.connect(self.parent.ccd_stopExp)
          self.inst_Start_p=QPushButton('START')
          self.inst_Start_p.clicked.connect(self.parent.ccd_startExp)
          
          # PAUSE usuniety 2026-12-01 (nigdy nie byl podlaczony); STOP i START zostaja na swoich miejscach
          grid.addWidget(self.inst_Snap_p, w,0)
          grid.addWidget(self.inst_Stop_p, w,2)
          grid.addWidget(self.inst_Start_p, w,3)

          w=w+1
          grid.setRowMinimumHeight(w, 12)  # air between the instrument's controls and its optical path
          w=w+1
          self.optics_p = OpticsPanel(self.parent, self.parent.optics_model, self.detector)
          grid.addWidget(self.optics_p, w, 0, 1, 5)
          grid.setRowStretch(w + 1, 1)  # spare height below, the panel keeps its own

          self.setLayout(grid)

      def mk_settings(self, grid, w):
          """Blok ustawien kamery od wiersza ``w``; zwraca nastepny wolny wiersz."""
          raise NotImplementedError

      # ---- wiersze bloku ustawien: kazdy od wiersza w, zwraca nastepny
      def mk_bin_row(self, grid, w):
          self.inst_Bin_l=QLabel("Binning:")
          self.inst_Bin_e=QLineEdit()
          self.inst_Bin_e.setReadOnly(True)
          theme.paint(self.inst_Bin_e, bg="field_bg")
          self.inst_Bin_s=QComboBox()
          self.inst_Bin_s.addItems(self.bins)
          self.inst_SetBin_p=QPushButton('Set')
          self.inst_SetBin_p.clicked.connect(self.parent.ccd_setBin)
          self.set_default(self.inst_Bin_s, "bin")
          self.add_row(grid, w, self.inst_Bin_l, self.inst_Bin_e, self.inst_Bin_s, self.inst_SetBin_p)
          return w + 1

      def mk_gain_row(self, grid, w):
          self.inst_gain_l=QLabel("GAIN:")
          self.inst_gain_e=QLineEdit()
          self.inst_gain_e.setReadOnly(True)
          theme.paint(self.inst_gain_e, bg="field_bg")
          self.inst_setGain_e=QComboBox()
          self.inst_setGain_e.addItems(self.gain_names)
          self.inst_setGain_p=QPushButton('Set')
          self.inst_setGain_p.clicked.connect(self.parent.ccd_setGain)
          self.set_default(self.inst_setGain_e, "gain", self.inst_gain_e)
          self.add_row(grid, w, self.inst_gain_l, self.inst_gain_e, self.inst_setGain_e, self.inst_setGain_p)
          return w + 1

      def mk_temp_row(self, grid, w):
          self.inst_ccdTemp_l=QLabel(self.temp_label)
          self.inst_ccdTemp_e=QLineEdit()
          self.inst_ccdTemp_e.setReadOnly(True)
          theme.paint(self.inst_ccdTemp_e, bg="field_bg")
          self.inst_setTemp_e=QLineEdit("" if self.temp_set is None else str(self.temp_set))
          theme.paint(self.inst_setTemp_e, bg="input_bg")
          self.inst_setTemp_e.setToolTip(f"Allowed: {self.temp_limits[0]} .. {self.temp_limits[1]} deg C")
          self.inst_setTemp_p=QPushButton('Set')
          self.inst_setTemp_p.clicked.connect(self.parent.ccd_setTemp)
          self.add_row(grid, w, self.inst_ccdTemp_l, self.inst_ccdTemp_e, self.inst_setTemp_e, self.inst_setTemp_p)
          return w + 1

      @staticmethod
      def add_row(grid, w, *widgets):
          for col, widget in enumerate(widgets):
              grid.addWidget(widget, w, col)

      def set_default(self, combo, key, shown=None):
          """Podpowiedz wartosci domyslnej z konfiguracji (inna ustawiona w kamerze = zolte pole ``shown``); wybor
          (Set) startuje od niej, nie od pierwszej pozycji listy (zgloszenie 2025-08)."""
          default = self.defaults.get(key)
          if not default:
              return
          if shown is not None:
              for widget in (shown, combo):
                  widget.setToolTip(f"Default: {default}. Yellow: the camera is set otherwise.")
          if combo.findText(default) >= 0:
              combo.setCurrentText(default)


class GenericCamera(CameraTab):
      """Kamera CCD: Mode, Binning, Subraster, GAIN, READ MODE, temperatura."""
      show_binning = True             # binning i subraster w oknie (Andor: nie)
      modes = ["Normal", "Sky", "JitterBox", "JitterRandom"]
      subraster = ["No", "Subraster1", "Subraster2", "Subraster3"]

      def mk_settings(self, grid, w):
          self.inst_Mode_l=QLabel("Mode:")
          self.inst_Mode_s=QComboBox()
          self.inst_Mode_s.addItems(self.modes)
          self.add_row(grid, w, self.inst_Mode_l, self.inst_Mode_s)
          w = self.mk_bin_row(grid, w + 1)
          self.inst_Subraster_l=QLabel("Subraster:")
          self.inst_Subraster_s=QComboBox()
          self.inst_Subraster_s.addItems(self.subraster)
          self.add_row(grid, w, self.inst_Subraster_l, self.inst_Subraster_s)
          w = self.mk_gain_row(grid, w + 1)
          w = self.mk_read_row(grid, w)
          w = self.mk_temp_row(grid, w)

          # Mode i Subraster: TOI ich (jeszcze) nie uzywa - wylaczone, zeby nie udawaly, ze dzialaja
          for widget in (self.inst_Mode_l, self.inst_Mode_s, self.inst_Subraster_l, self.inst_Subraster_s):
              widget.setEnabled(False)
              widget.setToolTip("Not used yet.")
          # bez binningu / subrastra pola zostaja (TOI czyta z nich ustawienia ekspozycji), tylko ich nie widac
          if not self.show_binning:
              for widget in (self.inst_Bin_l, self.inst_Bin_e, self.inst_Bin_s, self.inst_SetBin_p,
                             self.inst_Subraster_l, self.inst_Subraster_s):
                  widget.hide()
          return w

      def mk_read_row(self, grid, w):
          self.inst_read_l=QLabel("READ MODE:")
          self.inst_read_e=QLineEdit()
          self.inst_read_e.setReadOnly(True)
          theme.paint(self.inst_read_e, bg="field_bg")
          self.inst_setRead_e=QComboBox()
          self.inst_setRead_e.addItems(self.rm_names)
          self.inst_setRead_p=QPushButton('Set')
          self.inst_setRead_p.clicked.connect(self.parent.ccd_setReadMode)
          self.set_default(self.inst_setRead_e, "rm", self.inst_read_e)
          self.add_row(grid, w, self.inst_read_l, self.inst_read_e, self.inst_setRead_e, self.inst_setRead_p)
          return w + 1


class AndorCamera(GenericCamera):
      show_binning = False

      def title(self):
          return "ANDOR"


class CmosCamera(CameraTab):
      """Kamera CMOS (wg25): Binning, GAIN, temperatura sensora. Bez trybow odczytu (READ MODE) i bez nieuzywanych
      Mode / Subraster. Do uzupelnienia, gdy bedzie znana konfiguracja kamery (gain ciagly / offset ...)."""
      temp_label = "SENSOR TEMP.:"

      def mk_settings(self, grid, w):
          w = self.mk_bin_row(grid, w)
          w = self.mk_gain_row(grid, w)
          return self.mk_temp_row(grid, w)



# od najbardziej szczegolowej: pierwsza pasujaca wygrywa, generyczne na koncu
INSTRUMENT_CLASSES = [
    (lambda name, spec: spec.get("kind") == "spectrograph" and name == "beso", BesoSpectrograph),
    (lambda name, spec: spec.get("kind") == "camera" and str(spec.get("camera_model", "")).lower().startswith("andor"), AndorCamera),
    (lambda name, spec: spec.get("kind") == "camera" and spec.get("camera_kind") == "cmos", CmosCamera),
    (lambda name, spec: spec.get("kind") == "camera", GenericCamera),
    (lambda name, spec: spec.get("kind") == "spectrograph", GenericSpectrograph),
]


def instrument_class(name, spec):
    """The tab class of instrument ``name`` from its configuration ``spec``; None for a component that is not one."""
    for match, cls in INSTRUMENT_CLASSES:
        if match(name, spec):
            return cls
    return None


def science_instruments(components):
    """The science instruments of a telescope, ``[(name, spec)]`` in configuration order, from the published
    ``observatory.components``: those flagged ``scientific`` (as ``Telescope.get_detectors('scientific')`` in ocaboxapi);
    while no component has the flag yet, every camera / spectrograph except the guiders."""
    detectors = [(name, spec) for name, spec in components.items()
                 if isinstance(spec, dict) and instrument_class(name, spec) is not None]
    flagged = [(name, spec) for name, spec in detectors if "scientific" in (spec.get("flags") or ())]
    if flagged:
        return flagged
    return [(name, spec) for name, spec in detectors
            if "guider" not in name and (spec.get("display") or {}).get("glyph") != "guider"]
          

          
          
          
          
          
          
          
          
          
          
          
          
          
          
          
