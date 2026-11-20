"""Visual identity: a Rolls-Royce-inspired luxury financial terminal (3D glass + quiet motion).

* **Obsidian black** (#101113) dominates every surface. **Champagne gold** (#C6A66B) is used
  sparingly: hairline borders, the top light edge of glass panels, the active navigation item,
  section labels, and the one primary action. Nothing is gold for decoration.
* **3D glass**: panels are near-black translucent layers with a light gradient (lit from the top),
  a 1 px gold-tinted top edge (metallic reflection) and a deep black drop shadow (``depth``).
  No neon glow and no bright gradients.
* **Profit / loss** stay unmistakable: refined green and red, never gold.
* **4D motion** is slow and cinematic. ``Pulse`` breathes a status dot while a process runs (1.6 s),
  ``flash`` tints a moved value for ~0.7 s, and ``fade_in`` eases a page in when it is shown.
  Motion only ever marks a state change.

Applied to the whole QApplication, so every window, dialog and message box shares it.
Buttons choose a role with ``setObjectName`` (``primary``, ``lab``, ``scan``, ``publish``,
``autopilot``, ``kill``) and a state with the ``state`` property (``on`` / ``off``).
"""
from __future__ import annotations

from PySide6.QtCore import QEasingCurve, QObject, QPropertyAnimation, QTimer, QVariantAnimation
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QWidget

# ---------------------------------------------------------------- tokens
OBSIDIAN = "#101113"                                    # primary background
BG1, BG2, BG3, BG4 = "#141518", "#18191D", "#1D1F24", "#23252B"   # glass elevation 1-4
GOLD, GOLD_HI, GOLD_LO = "#C6A66B", "#E2CC9C", "#8C7246"         # champagne gold + metallic light / shade
HAIR = "rgba(198,166,107,0.16)"                        # gold hairline
HAIR_HI = "rgba(198,166,107,0.42)"
EDGE = "rgba(255,255,255,0.05)"                        # neutral glass edge
TEXT, TEXT2, MUTED = "#ECE8E1", "#A8A39A", "#6F6B64"   # warm ivory text
PROFIT, LOSS, WARN = "#3DBE84", "#E0524D", "#D9A441"   # bullish / bearish / caution


def _glass(top: str = "rgba(255,255,255,0.045)", bottom: str = "rgba(255,255,255,0.012)") -> str:
    return f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {top}, stop:1 {bottom})"


GOLD_METAL = (f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {GOLD_HI}, stop:0.45 {GOLD}, stop:1 {GOLD_LO})")
GOLD_METAL_HOVER = (f"qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #EEDCB3, stop:0.45 #D2B57C, stop:1 {GOLD})")

QSS = f"""
QMainWindow, QDialog, QWidget {{ background-color: {OBSIDIAN}; color: {TEXT};
    font-family: 'Segoe UI Variable Text', 'Segoe UI', 'Inter', Arial, sans-serif; font-size: 13px; }}
QLabel {{ background: transparent; }}
QToolTip {{ background: {BG3}; color: {TEXT}; border: 1px solid {HAIR_HI}; padding: 7px 9px; border-radius: 8px; }}

/* ---- floating black navigation panel ---- */
QFrame#sidebar {{ background: {_glass('rgba(255,255,255,0.03)', 'rgba(255,255,255,0.0)')}; border: 1px solid {EDGE};
    border-top: 1px solid {HAIR}; border-radius: 18px; }}
QLabel#brand {{ color: {TEXT}; font-size: 15px; font-weight: 600; letter-spacing: 4px; }}
QLabel#brandSub {{ color: {GOLD}; font-size: 9px; font-weight: 600; letter-spacing: 5px; }}
QFrame#brandRule {{ background: {HAIR_HI}; max-height: 1px; min-height: 1px; border: none; }}
QListWidget#nav {{ background: transparent; border: none; padding: 2px 6px; outline: 0; }}
QListWidget#nav::item {{ color: {TEXT2}; padding: 9px 12px; margin: 1px 0; border-radius: 10px;
    border-left: 2px solid transparent; }}
QListWidget#nav::item:hover {{ background: rgba(255,255,255,0.035); color: {TEXT}; }}
QListWidget#nav::item:selected {{ background: rgba(198,166,107,0.085); color: {GOLD_HI}; font-weight: 600;
    border-left: 2px solid {GOLD}; }}

/* ---- hero glass panel ---- */
QFrame#hero {{ background: {_glass()}; border: 1px solid {EDGE}; border-top: 1px solid {HAIR_HI}; border-radius: 18px; }}
QLabel#banner {{ color: {TEXT}; font-size: 15px; font-weight: 600; letter-spacing: 1px; }}
QLabel#status {{ color: {TEXT2}; font-size: 11px; }}
QLabel#fieldLabel {{ color: {GOLD}; font-size: 9px; font-weight: 700; letter-spacing: 2px; }}
QLabel#limitUsed {{ color: {TEXT2}; font-size: 11px; font-weight: 600; }}
QLabel#limitUsed[state="near"] {{ color: {WARN}; }}
QLabel#limitUsed[state="full"] {{ color: {LOSS}; }}
QLabel#pageTitle {{ color: {TEXT}; font-size: 21px; font-weight: 300; letter-spacing: 2px; padding: 2px; }}
QLabel#pageKicker {{ color: {GOLD}; font-size: 9px; font-weight: 700; letter-spacing: 3px; }}

/* ---- inputs ---- */
QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit, QDateEdit {{ background: {BG1}; color: {TEXT};
    border: 1px solid {EDGE}; border-bottom: 1px solid {HAIR}; border-radius: 9px; padding: 5px 10px; min-height: 20px;
    selection-background-color: rgba(198,166,107,0.35); selection-color: #FFFFFF; }}
QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover {{ border: 1px solid {HAIR_HI}; }}
QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{ border: 1px solid {GOLD}; }}
QComboBox::drop-down {{ border: none; width: 22px; }}
QComboBox QAbstractItemView {{ background: {BG2}; color: {TEXT}; border: 1px solid {HAIR_HI}; outline: 0; padding: 4px;
    selection-background-color: rgba(198,166,107,0.18); selection-color: {GOLD_HI}; }}
QSpinBox::up-button, QSpinBox::down-button, QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    background: transparent; border: none; width: 16px; }}

/* ---- buttons: black glass, gold only where it matters ---- */
QPushButton {{ background: {_glass('rgba(255,255,255,0.06)', 'rgba(255,255,255,0.02)')}; color: {TEXT};
    font-weight: 600; letter-spacing: 0.5px; padding: 8px 16px; border-radius: 11px;
    border: 1px solid {EDGE}; border-top: 1px solid rgba(255,255,255,0.10); border-bottom: 1px solid rgba(0,0,0,0.6); }}
QPushButton:hover {{ border: 1px solid {HAIR_HI}; color: {GOLD_HI}; }}
QPushButton:pressed {{ background: rgba(255,255,255,0.02); padding-top: 9px; padding-bottom: 7px; }}
QPushButton:disabled {{ color: {MUTED}; border: 1px solid {EDGE}; }}
QPushButton#scan, QPushButton#primary {{ background: {GOLD_METAL}; color: #15130F; border: 1px solid {GOLD_LO};
    border-top: 1px solid #F3E4C2; }}
QPushButton#scan:hover, QPushButton#primary:hover {{ background: {GOLD_METAL_HOVER}; color: #0E0D0B; }}
QPushButton#autopilot[state="on"] {{ color: {GOLD_HI}; border: 1px solid {GOLD}; background: rgba(198,166,107,0.10); }}
QPushButton#kill {{ color: #E7B4B1; border: 1px solid rgba(224,82,77,0.35); background: rgba(224,82,77,0.06); }}
QPushButton#kill:hover {{ color: #FFFFFF; border: 1px solid rgba(224,82,77,0.7); }}
QPushButton#kill[state="on"] {{ color: #FFFFFF; background: rgba(224,82,77,0.55); border: 1px solid {LOSS}; }}

/* ---- KPI glass cards ---- */
QFrame#card {{ background: {_glass()}; border: 1px solid {EDGE}; border-top: 1px solid {HAIR}; border-radius: 16px; }}
QLabel#cardTitle {{ color: {MUTED}; font-size: 9px; font-weight: 700; letter-spacing: 2px; }}
QLabel#cardValue {{ color: {TEXT}; font-size: 19px; font-weight: 400; letter-spacing: 0.5px; }}
QLabel#cardValue[accent="true"] {{ color: {GOLD_HI}; font-weight: 500; }}
QLabel#cardValue[sign="up"] {{ color: {PROFIT}; }}
QLabel#cardValue[sign="down"] {{ color: {LOSS}; }}
QLabel#cardValue[flash="up"] {{ color: #8FE3BA; }}
QLabel#cardValue[flash="down"] {{ color: #F2A19D; }}

/* ---- tables, logs, tabs ---- */
QTableWidget, QTableView, QListWidget {{ background: {BG1}; alternate-background-color: #16171A; color: {TEXT};
    gridline-color: rgba(255,255,255,0.035); border: 1px solid {EDGE}; border-radius: 14px;
    selection-background-color: rgba(198,166,107,0.16); selection-color: {GOLD_HI}; }}
QTableWidget::item {{ padding: 4px 8px; border: none; }}
QHeaderView {{ background: transparent; }}
QHeaderView::section {{ background: {BG2}; color: {GOLD}; font-size: 11px; font-weight: 600; letter-spacing: 1px;
    padding: 9px 8px; border: none; border-bottom: 1px solid {HAIR_HI}; }}
QHeaderView::section:vertical {{ color: {MUTED}; border-bottom: none; border-right: 1px solid {EDGE}; padding: 4px 8px; }}
QTableCornerButton::section {{ background: {BG2}; border: none; }}
QTextEdit, QPlainTextEdit {{ background: {BG1}; color: #CFC8BC; border: 1px solid {EDGE}; border-top: 1px solid {HAIR};
    border-radius: 14px; padding: 8px; font-family: 'Cascadia Mono', Consolas, monospace; font-size: 12px; }}
QTabWidget::pane {{ border: 1px solid {EDGE}; border-top: 1px solid {HAIR}; border-radius: 14px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {TEXT2}; padding: 8px 16px; margin-right: 2px; border: none;
    border-bottom: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QTabBar::tab:selected {{ color: {GOLD_HI}; border-bottom: 2px solid {GOLD}; }}
QCheckBox {{ spacing: 7px; color: {TEXT2}; }}
QCheckBox::indicator {{ width: 15px; height: 15px; border-radius: 4px; border: 1px solid {HAIR_HI}; background: {BG1}; }}
QCheckBox::indicator:checked {{ background: {GOLD}; border: 1px solid {GOLD_HI}; }}
QGroupBox {{ border: 1px solid {EDGE}; border-top: 1px solid {HAIR}; border-radius: 14px; margin-top: 14px; padding-top: 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 14px; color: {GOLD}; letter-spacing: 2px; }}
QProgressBar {{ background: {BG1}; border: 1px solid {EDGE}; border-radius: 6px; height: 8px; text-align: center; color: {TEXT2}; }}
QProgressBar::chunk {{ background: {GOLD_METAL}; border-radius: 6px; }}

/* ---- scrollbars: almost invisible until used ---- */
QScrollBar:vertical {{ background: transparent; width: 9px; margin: 3px; }}
QScrollBar::handle:vertical {{ background: rgba(255,255,255,0.08); border-radius: 4px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: {HAIR_HI}; }}
QScrollBar:horizontal {{ background: transparent; height: 9px; margin: 3px; }}
QScrollBar::handle:horizontal {{ background: rgba(255,255,255,0.08); border-radius: 4px; min-width: 30px; }}
QScrollBar::handle:horizontal:hover {{ background: {HAIR_HI}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QMessageBox {{ background: {BG2}; }}
QMessageBox QLabel {{ color: {TEXT}; }}
"""


def apply(app: QApplication | None = None) -> None:
    """The same identity on every window, dialog and message box."""
    app = app or QApplication.instance()
    if app is not None:
        app.setStyleSheet(QSS)


# ---------------------------------------------------------------- 3D helpers

def depth(w: QWidget, level: int = 2) -> QWidget:
    """Deep, soft black shadow under a glass panel (light from above). Level 1-4."""
    eff = QGraphicsDropShadowEffect(w)
    eff.setBlurRadius(18 + 10 * level)
    eff.setOffset(0, 4 + 3 * level)
    eff.setColor(QColor(0, 0, 0, 120 + 25 * level))
    w.setGraphicsEffect(eff)
    return w


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
    w.update()


def set_prop(w: QWidget, name: str, value) -> None:
    if w.property(name) != value:
        w.setProperty(name, value)
        repolish(w)


# ---------------------------------------------------------------- 4D helpers (slow, cinematic)

class Pulse(QObject):
    """Status dot: breathes slowly while running, steady when idle, red when stopped."""

    def __init__(self, label, parent=None) -> None:
        super().__init__(parent)
        self.label = label
        self.anim = QVariantAnimation(self)
        self.anim.setStartValue(0.30)
        self.anim.setEndValue(1.0)
        self.anim.setDuration(1600)
        self.anim.setEasingCurve(QEasingCurve.InOutSine)
        self.anim.valueChanged.connect(self._paint)
        self.anim.finished.connect(self._bounce)
        self.color = QColor(PROFIT)
        self.running = False
        self.set_state("idle")

    def _paint(self, a) -> None:
        c = QColor(self.color)
        self.label.setStyleSheet(f"color: rgba({c.red()},{c.green()},{c.blue()},{float(a):.2f}); "
                                 "font-size: 12px; background: transparent;")

    def _bounce(self) -> None:
        if not self.running:
            return
        fwd = self.anim.direction() == QVariantAnimation.Forward
        self.anim.setDirection(QVariantAnimation.Backward if fwd else QVariantAnimation.Forward)
        self.anim.start()

    def set_state(self, state: str) -> None:
        """'running' (green, breathing), 'busy' (gold, breathing), 'idle' (grey), 'stopped' (red)."""
        self.color = QColor({"running": PROFIT, "busy": GOLD, "idle": MUTED, "stopped": LOSS}.get(state, MUTED))
        live = state in ("running", "busy")
        if live and not self.running:
            self.running = True
            self.anim.start()
        elif not live:
            self.running = False
            self.anim.stop()
            self._paint(1.0)
        self.label.setText("●")


def flash(label, direction: str, ms: int = 700) -> None:
    """Tint a value green ('up') or red ('down') for a moment."""
    set_prop(label, "flash", direction)
    QTimer.singleShot(ms, lambda: set_prop(label, "flash", ""))


def fade_in(w: QWidget, ms: int = 320) -> None:
    """Ease a page in (opacity 0 -> 1). The effect is removed afterwards so the page stays crisp."""
    eff = QGraphicsOpacityEffect(w)
    w.setGraphicsEffect(eff)
    anim = QPropertyAnimation(eff, b"opacity", w)
    anim.setDuration(ms)
    anim.setStartValue(0.0)
    anim.setEndValue(1.0)
    anim.setEasingCurve(QEasingCurve.OutCubic)
    anim.finished.connect(lambda: w.setGraphicsEffect(None))
    anim.start()
    w._fade_anim = anim                      # keep a reference while it runs
