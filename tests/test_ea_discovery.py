"""Reading the EA attached in an MT5 terminal and adopting its strategies into the EA filter."""
from __future__ import annotations

import json
import os

from execution import ea_discovery as d
from execution.ea_guard import load_filter, save_filter

CHR = """<chart>
id=1
symbol=XAUUSD
period_type=0
period_size=15
<window>
height=100
</window>
<expert>
name=vsa 10sta
path=Experts\\vsa 10sta.ex5
expertmode=1
<inputs>
=== 1. Risk ====
InpRiskPercent=0.25
InpV01_On=true
InpV01_Magic=906001
InpV02_On=false
InpV02_Magic=906002
</inputs>
</expert>
</chart>
"""

SRC = """//|  V01 (#10) Wyckoff Jump Across the Creek (JAC / BOI)             |
#property description "VSA & Wyckoff Top 10"
input ulong InpV01_Magic = 906001;
input ulong InpV02_Magic = 906002;
void f(){ ExecuteSymbolOrder(sym, ORDER_TYPE_BUY, slDist, InpV01_Magic, "V01_Wyckoff_JAC_" + tf);
          ExecuteSymbolOrder(sym, ORDER_TYPE_BUY, slDist, InpV02_Magic, "V02_3Bar_" + tf); }
"""


def _terminal(tmp_path, chr_text=CHR, src=SRC, name="vsa 10sta"):
    install = tmp_path / "Program Files" / "MT5-2"
    install.mkdir(parents=True)
    exe = install / "terminal64.exe"
    exe.write_bytes(b"")
    data = tmp_path / "AppData" / "MetaQuotes" / "Terminal" / "ABC"
    (data / "MQL5" / "Profiles" / "Charts" / "Default").mkdir(parents=True)
    (data / "MQL5" / "Experts").mkdir(parents=True)
    (data / "origin.txt").write_bytes(str(install).encode("utf-16"))
    (data / "MQL5" / "Profiles" / "Charts" / "Default" / "chart01.chr").write_bytes(chr_text.encode("utf-16"))
    if src:
        (data / "MQL5" / "Experts" / f"{name}.mq5").write_text(src, encoding="utf-8")
    return str(exe), str(tmp_path / "AppData")


def test_discover_reads_chart_inputs_and_source_labels(tmp_path) -> None:
    exe, appdata = _terminal(tmp_path)
    eas = d.discover(exe, appdata)
    assert len(eas) == 1
    ea = eas[0]
    assert (ea["name"], ea["symbol"], ea["timeframe"]) == ("vsa 10sta", "XAUUSD", "M15")
    assert ea["inputs"]["InpRiskPercent"] == "0.25"
    assert [(s["magic"], s["label"], s["enabled"]) for s in ea["strategies"]] == [
        (906001, "V01_Wyckoff_JAC", True), (906002, "V02_3Bar", False)]
    assert "VSA & Wyckoff Top 10" in ea["description"]


def test_ai_ea_is_ignored_and_code_magic_ranges(tmp_path) -> None:
    exe, appdata = _terminal(tmp_path, CHR.replace("vsa 10sta", "AI_Execution_Bridge_EA"))
    assert d.discover(exe, appdata) == []
    src = "#define MAGIC_BASE_60 960000\nbool IsMine(ulong magic){return(magic >= MAGIC_BASE_60 + 1 && magic <= MAGIC_BASE_60 + 3);}"
    chr_text = CHR.split("<inputs>")[0] + "</expert>\n</chart>\n"
    exe2, appdata2 = _terminal(tmp_path / "b", chr_text, src)
    assert [s["magic"] for s in d.discover(exe2, appdata2)[0]["strategies"]] == [960001, 960002, 960003]


def test_sync_profile_adopts_without_overriding_user_choice(tmp_path) -> None:
    exe, appdata = _terminal(tmp_path)
    prof = tmp_path / "prof"
    (prof / "config").mkdir(parents=True)
    (prof / "config" / "settings.json").write_text(json.dumps({"environment": {"mt5_terminal_path": exe}}))
    fpath = str(prof / "config" / "ea_filter.json")
    save_filter({"sources": {"906001": {"mode": "COPY", "name": "mine"}}}, fpath)
    d.sync_profile(str(prof), appdata)
    src = load_filter(fpath)["sources"]
    assert src["906001"]["mode"] == "COPY"                      # user's setting kept
    assert src["906002"]["mode"] == "OFF" and src["906002"]["auto"]   # disabled strategy -> OFF
    rep = json.load(open(os.path.join(prof, "reports", "attached_eas.json")))
    assert rep["eas"][0]["name"] == "vsa 10sta"
