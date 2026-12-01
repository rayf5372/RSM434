"""Excel regime monitor: a one-page dashboard driven by formulas over the month-end readings.

`build()` is called from the last section of IP3_Regime_Study.ipynb. The regime rules live in Excel formulas on
the Readings tab, so the desk can add a month-end without Python: paste new closes on 'VIX daily' and type the
date, IG OAS and Treasury yields on the next Readings row. The HMM state comes from the notebook; if it is left
blank, the sheet falls back to the VIX >= 20 proxy.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pandas as pd
from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.marker import DataPoint
from openpyxl.formatting.rule import FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.formula import ArrayFormula

import regimes as rg

INK, MUTED, LINE, HEAD, TILE = "1C1915", "6B645C", "E4DFD6", "4A453F", "F1EEE9"
INPUT = "1F4E9A"
RED, GREEN, AMBER, BLUE, GREY = "9B2C2C", "1F7A4D", "8A6A12", "1D4E89", "9B9389"
NICK_FILL = {"Calm": GREEN, "Waking up": AMBER, "Stress": RED, "Recovery": BLUE}
CONF_FILL = {"High": GREEN, "Medium": "B08A1E", "Low": GREY}
FONT = "Calibri"
VIX_LAST_ROW = 8001  # 'VIX daily' rows the formulas scan
FIRST_ROW = 5  # first data row on Readings
SPARE_ROWS = 36  # formula rows prepared below the last reading
READINGS_START = "2008-01"  # three month-ends of lead-in before the first reading (Aug 2008)
HISTORY = 16  # month-ends in the history strip

THIN = Side(style="thin", color=LINE)
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _font(size=11, bold=False, color=INK, italic=False):
    return Font(name=FONT, size=size, bold=bold, color=color, italic=italic)


def _fill(color):
    return PatternFill("solid", fgColor=color)


def _cf_fill(color):
    """Conditional formats paint a solid fill with the background colour."""
    return PatternFill(fill_type="solid", start_color=color, end_color=color)


def _put(ws, rng, value, font=None, fill=None, align=None, fmt=None, border=None):
    """Write a value (or formula) into a cell or merged range and style every cell in it."""
    if ":" in rng:
        ws.merge_cells(rng)
    first = ws[rng.split(":")[0]]
    first.value = value
    cells = ws[rng] if ":" in rng else ((first,),)
    for row in cells:
        for c in row:
            if font is not None:
                c.font = font
            if fill is not None:
                c.fill = fill
            if align is not None:
                c.alignment = align
            if fmt is not None:
                c.number_format = fmt
            if border is not None:
                c.border = border
    return first


LEFT = Alignment(horizontal="left", vertical="center", wrap_text=True)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
RIGHT = Alignment(horizontal="right", vertical="center")
TOP_LEFT = Alignment(horizontal="left", vertical="top", wrap_text=True)


def _widths(ws, widths: dict[str, float]):
    for col, w in widths.items():
        ws.column_dimensions[col].width = w


# ---------------------------------------------------------------- data tabs

def _vix_daily(wb, daily: pd.DataFrame):
    ws = wb.create_sheet("VIX daily")
    ws["A1"], ws["B1"] = "Date", "VIX close"
    for c in ("A1", "B1"):
        ws[c].font = _font(10, True, "FFFFFF")
        ws[c].fill = _fill(HEAD)
    vix = daily["VIXCLS"].dropna().loc["2007-01-01":]
    for i, (d, v) in enumerate(vix.items(), start=2):
        ws.cell(i, 1, d.to_pydatetime()).number_format = "d mmm yyyy"
        ws.cell(i, 2, float(v)).number_format = "0.00"
        ws.cell(i, 1).font = ws.cell(i, 2).font = _font(10, color=INPUT)
    _put(ws, "D1", "Paste new daily closes (FRED VIXCLS or Bloomberg VIX Index) below the last row, oldest first. "
         f"The 12-month median on Readings scans rows 2 to {VIX_LAST_ROW}.", _font(10, color=MUTED), align=LEFT)
    ws.merge_cells("D1:J3")
    _widths(ws, {"A": 13, "B": 11})
    ws.freeze_panes = "A2"


READING_COLS = [
    ("Month-end", 12), ("IG OAS (bp)", 10), ("2y (%)", 8), ("5y (%)", 8), ("HMM state", 11), ("P(Calm)", 8),
    ("Note", 30), ("VIX close", 9), ("VIX 12m median", 10), ("VIX 1m change", 10), ("Credit 3m change (bp)", 11),
    ("2s5s (bp)", 9), ("2s5s 3m change (bp)", 11), ("Vol regime", 12), ("Regime", 11), ("Credit", 11),
    ("2s5s", 11), ("HMM used", 20), ("Playbook row", 20),
]


def _reading_formulas(r: int) -> dict[str, object]:
    d, v = f"'VIX daily'!$A$2:$A${VIX_LAST_ROW}", f"'VIX daily'!$B$2:$B${VIX_LAST_ROW}"
    calm = f'OR(E{r}="Calm",AND(E{r}="",H{r}<20))'
    return {
        "H": ArrayFormula(f"H{r}", f'=IF($A{r}="","",INDEX({v},MATCH(MAX(IF({d}<=$A{r},{d})),{d},0)))'),
        "I": ArrayFormula(f"I{r}", f'=IF($A{r}="","",MEDIAN(IF(({d}>$A{r}-365)*({d}<=$A{r}),{v})))'),
        "J": f'=IF(AND(ISNUMBER(H{r}),ISNUMBER(H{r - 1})),H{r}-H{r - 1},"")',
        "K": f'=IF(AND(ISNUMBER(B{r}),ISNUMBER(B{r - 3})),B{r}-B{r - 3},"")',
        "L": f'=IF(AND(ISNUMBER(C{r}),ISNUMBER(D{r})),(D{r}-C{r})*100,"")',
        "M": f'=IF(AND(ISNUMBER(L{r}),ISNUMBER(L{r - 3})),L{r}-L{r - 3},"")',
        "N": f'=IF(OR(I{r}="",J{r}=""),"",IF(H{r}>I{r},"High","Low")&"/"&IF(J{r}>0,"Rising","Falling"))',
        "O": (f'=IF(N{r}="","",IF(N{r}="Low/Falling","Calm",IF(N{r}="Low/Rising","Waking up",'
              f'IF(N{r}="High/Rising","Stress","Recovery"))))'),
        "P": f'=IF(K{r}="","",IF(K{r}>0,"Widening","Tightening"))',
        "Q": f'=IF(M{r}="","",IF(M{r}>0,"Steepening","Flattening"))',
        "R": f'=IF(H{r}="","",IF(E{r}<>"",E{r},IF(H{r}>=20,"Proxy: VIX ≥ 20","Proxy: VIX < 20")))',
        "S": (f'=IF(N{r}="","",IF(N{r}="Low/Falling",IF(P{r}="Widening","Calm, credit widening","Calm"),'
              f'IF(N{r}="Low/Rising","Waking up",IF(N{r}="High/Rising",'
              f'IF({calm},"Stress, false alarm","Stress, confirmed"),"Recovery"))))'),
    }


def _readings(wb, readings: pd.DataFrame, states: pd.DataFrame, notes: dict) -> int:
    """Month-end table: inputs (blue) and the rules as formulas. Returns the last data row."""
    ws = wb.create_sheet("Readings")
    _put(ws, "A1", "Month-end readings", _font(16, True))
    _put(ws, "A2:S2", "Blue columns are inputs. Columns H to S are the regime rules as formulas: copy the last "
         "formula row down if you run out. HMM state comes from the notebook; leave it blank to use the VIX ≥ 20 "
         "proxy. Rows before Aug 2008 are lead-in for the 3-month changes.", _font(10, color=MUTED), align=LEFT)
    ws.row_dimensions[2].height = 28
    _put(ws, "A3:G3", "INPUTS", _font(9, True, INPUT), align=LEFT)
    _put(ws, "H3:S3", "RULES (formulas)", _font(9, True, MUTED), align=LEFT)
    for j, (name, width) in enumerate(READING_COLS, start=1):
        _put(ws, f"{get_column_letter(j)}4", name, _font(9, True, "FFFFFF"), _fill(HEAD), CENTER, border=BOX)
        ws.column_dimensions[get_column_letter(j)].width = width
    ws.row_dimensions[4].height = 30

    rows = readings.loc[READINGS_START:]
    formats = {"A": "d mmm yyyy", "B": "0", "C": "0.00", "D": "0.00", "F": "0.00", "H": "0.00", "I": "0.00",
               "J": "+0.00;-0.00;0.00", "K": "+0;-0;0", "L": "0", "M": "+0;-0;0"}
    last = FIRST_ROW + len(rows) - 1
    for i in range(len(rows) + SPARE_ROWS):
        r = FIRST_ROW + i
        if i < len(rows):
            t, row = rows.index[i], rows.iloc[i]
            lead_in = t.to_period("M") < rg.FIRST_READING
            values = {"A": t.to_pydatetime(), "B": float(row["credit_bp"]), "C": float(row["dgs2"]),
                      "D": float(row["dgs5"]), "G": notes.get(t, "")}
            if t in states.index:
                values["E"] = states.at[t, "hmm_state"]
                values["F"] = float(states.at[t, "p_Calm"])
            for col, val in values.items():
                ws[f"{col}{r}"] = val
                ws[f"{col}{r}"].font = _font(10, color=GREY if lead_in else INPUT)
        for col, formula in _reading_formulas(r).items():
            ws[f"{col}{r}"] = formula
            ws[f"{col}{r}"].font = _font(10, color=GREY if i < len(rows) and lead_in else INK)
        for col, fmt in formats.items():
            ws[f"{col}{r}"].number_format = fmt
    ws.freeze_panes = f"B{FIRST_ROW}"
    return last


PLAYBOOK_COLS = [("Playbook row", 20), ("Reading", 22), ("Action", 28), ("Trigger", 28), ("Favour", 22),
                 ("Avoid", 22), ("Confidence", 11), ("Months", 8), ("Months by half", 10), ("Evidence", 56)]


def _playbook(wb, table: pd.DataFrame):
    ws = wb.create_sheet("Playbook")
    _put(ws, "A1", "The playbook", _font(16, True))
    _put(ws, "A2:J2", "For each reading: what to favour, what to avoid, and how far the evidence lets you trust the "
         "call. Evidence is the month after each reading, Sep 2008 to Oct 2026 (218 months). Sharpe is excess over "
         "3-month T-bills.", _font(10, color=MUTED), align=LEFT)
    ws.row_dimensions[2].height = 28
    for j, (h, _) in enumerate(PLAYBOOK_COLS, start=1):
        _put(ws, f"{get_column_letter(j)}4", h, _font(10, True, "FFFFFF"), _fill(HEAD), CENTER, border=BOX)
    for i, (row, v) in enumerate(table.iterrows(), start=5):
        vals = [row, v["reading"], v["call"], v["trigger"], v["favour"], v["avoid"], v["confidence"], v["months"],
                v["months_by_half"], v["evidence"]]
        for j, val in enumerate(vals, start=1):
            _put(ws, f"{get_column_letter(j)}{i}", val, _font(10, j == 1), align=TOP_LEFT if j != 8 else CENTER,
                 border=BOX)
        ws[f"G{i}"].fill = _fill(CONF_FILL[v["confidence"]])
        ws[f"G{i}"].font = _font(10, True, "FFFFFF")
        ws[f"G{i}"].alignment = CENTER
        ws.row_dimensions[i].height = 62
    end = 5 + len(table)
    text = [
        ("Confidence rule", True),
        ("High: the lead verdict against the S&P holds in both halves (Sep 2008 to Sep 2017, Oct 2017 to Oct 2026) "
         "with 30+ months in each half. Medium: holds in both halves, under 30 months in a half. Low: flips between "
         "halves, or fewer than 15 months. Calm with credit widening is a modifier inside Calm and is rated by hand.", False),
        ("How Stress is split", True),
        ("A Stress reading (VIX above its 12-month median and rising) is confirmed when the hidden Markov model's "
         "filtered state at that month-end is Transition or Stress. When it reads Calm, VIX is above its median "
         "but low (17.9 on average), the tail is close to Calm, and the S&P has beaten PPUT in both halves.", False),
        ("Caveats on every call", True),
        ("The Cboe indices are hypothetical: back-calculated before launch, with no trading costs, fees or taxes, so "
         "real funds lag. Calls rank risk-adjusted outcomes; they are not return forecasts. Readings are month-end "
         "only: a mid-month flip (12 Sep 2008) waits for the next month-end. HMM parameters are fitted on the full "
         "evidence window and then frozen.", False),
    ]
    for k, (line, bold) in enumerate(text):
        r = end + 1 + k
        _put(ws, f"A{r}:J{r}", line, _font(10 if not bold else 11, bold, INK if bold else MUTED), align=LEFT)
        ws.row_dimensions[r].height = 16 if bold else 44
    _widths(ws, {get_column_letter(j): w for j, (_, w) in enumerate(PLAYBOOK_COLS, start=1)})
    ws.freeze_panes = "B5"


def _evidence(wb, metrics: pd.DataFrame, stability: pd.DataFrame):
    ws = wb.create_sheet("Evidence")
    _put(ws, "A1", "Evidence by playbook row", _font(16, True))
    _put(ws, "B2:N2", "Each row: one series in the months after one playbook reading, Sep 2008 to Oct 2026. Return is "
         "geometric and annualized. CVaR and worst month are losses in the month. Halves: Sep 2008 to Sep 2017 and "
         "Oct 2017 to Oct 2026. Column A is the lookup key for the Monitor.", _font(10, color=MUTED), align=LEFT)
    ws.row_dimensions[2].height = 28
    heads = ["Key", "Playbook row", "Series", "Strategy", "Type", "Holds", "Months", "Sharpe", "Ann. return",
             "95% CVaR", "Worst month", "Beta", "Sharpe 2008-17", "Sharpe 2017-26"]
    for j, h in enumerate(heads, start=1):
        _put(ws, f"{get_column_letter(j)}4", h, _font(9, True, "FFFFFF"), _fill(HEAD), CENTER, border=BOX)
    merged = metrics.merge(stability[["group", "asset", "sharpe_first", "sharpe_second"]], on=["group", "asset"])
    fmts = [None, None, None, None, None, None, "0", "0.00", "0.0%", "0.0%", "0.0%", "0.00", "0.00", "0.00"]
    r = 5
    for row in rg.PLAYBOOK.index:
        for asset in rg.ASSETS:
            m = merged[(merged["group"] == row) & (merged["asset"] == asset)].iloc[0]
            name, holds, _, kind, _ = rg.STRATEGIES.get(asset, ("S&P 500 total return", "S&P 500", "", "Benchmark", ""))
            vals = [f"{row}|{asset}", row, asset, name, kind, holds, int(m["n"]), m["sharpe"], m["ann_return"],
                    m["cvar_95"], m["worst_return"], m["beta"], m["sharpe_first"], m["sharpe_second"]]
            for j, (val, fmt) in enumerate(zip(vals, fmts), start=1):
                c = ws.cell(r, j, None if pd.isna(val) else (float(val) if isinstance(val, float) else val))
                c.font = _font(10, asset == rg.BENCHMARK, GREY if j == 1 else INK)
                c.border = BOX
                if fmt:
                    c.number_format = fmt
            r += 1
    _widths(ws, {"A": 26, "B": 20, "C": 8, "D": 20, "E": 11, "F": 9, "G": 8, "H": 8, "I": 10, "J": 9, "K": 10,
                 "L": 7, "M": 12, "N": 12})
    from openpyxl.formatting.rule import ColorScaleRule
    ws.conditional_formatting.add(f"H5:H{r - 1}", ColorScaleRule(start_type="num", start_value=-1, start_color="F2C9C4",
                                                                  mid_type="num", mid_value=0.5, mid_color="FFFFFF",
                                                                  end_type="num", end_value=1.6, end_color="BFE3C8"))
    ws.freeze_panes = "D5"


def _notes(wb, info: dict, built: str):
    ws = wb.create_sheet("Notes")
    lines = [
        ("How to read the Monitor", True),
        ("The rules read the regime at each month-end from data known that day. The call is the playbook row for that "
         "reading and applies to the following month. The three time-series charts show the signals behind it (the "
         "last 500 VIX sessions, the last 36 month-ends). The bar chart shows each series' Sharpe in the months that "
         "followed the same reading, Sep 2008 to Oct 2026. Every chart follows the data as rows are added.", False),
        ("Update it at a month-end without Python", True),
        ("1. VIX daily: paste the new daily closes below the last row.", False),
        ("2. Readings: on the first empty row type the month-end date (the last VIX session of the month), the IG OAS in "
         "bp (Bloomberg LUACOAS Index), and the 2-year and 5-year yields (FRED DGS2, DGS5). The formulas fill the rest.", False),
        ("3. HMM state: leave it blank and the sheet uses VIX ≥ 20 as the proxy (in Stress months it matches the HMM "
         "split in 59 of 68 months), or re-run the notebook to fill it.", False),
        ("4. The Monitor follows the last row with a date. The scenario line needs the notebook and says when it is stale.", False),
        ("Update it with Python", True),
        ("Run IP3_Regime_Study.ipynb with REFRESH_FRED = True. It downloads the FRED series, rebuilds every reading and "
         "the HMM state, and rewrites this workbook. Refresh data/bloomberg/bbg_data.xlsx on a terminal for the "
         "strategy indices and LUACOAS.", False),
        ("Data in this build", True),
        (f"Bloomberg data runs to {info['bloomberg_last']:%d %b %Y}. After that the credit spread is carried forward with "
         f"the daily change in ICE BofA's IG OAS (FRED BAMLC0A0CM), which made the same widening or tightening call "
         f"as LUACOAS at every month-end both cover. VIX runs to {info['vix_last']:%d %b %Y}. Built {built}.", False),
        ("Definitions", True),
        ("Vol regime: VIX above or below the median of its daily closes over the trailing 365 days (High/Low), and up "
         "or down from the previous month-end (Rising/Falling). Credit: sign of the 3-month change in the IG spread. "
         "A tie counts as Low, Falling or Tightening. 2s5s slope: tracked, not used in the calls.", False),
    ]
    for k, (line, bold) in enumerate(lines, start=1):
        _put(ws, f"A{k}:J{k}", line, _font(12 if bold else 10, bold, INK if bold else MUTED), align=LEFT)
        ws.row_dimensions[k].height = 20 if bold else 40
    _widths(ws, {c: 14 for c in "ABCDEFGHIJ"})


# ---------------------------------------------------------------- calc and dashboard

DAILY_POINTS = 500  # VIX sessions in the daily chart
MONTHLY_POINTS = 36  # month-ends in the monthly charts


def _lookup(col: str) -> str:
    return f'=IFERROR(INDEX(Playbook!${col}:${col},MATCH({{row}},Playbook!$A:$A,0)),"")'


CALC = [  # (key, label, formula) from row 2 down on the Calc tab; {key} is another Calc cell
    ("last", "Latest row on Readings", "=MATCH(9.99E+307,Readings!$A:$A)"),
    ("date", "Month-end", "=INDEX(Readings!$A:$A,{last})"),
    ("vix", "VIX", "=INDEX(Readings!$H:$H,{last})"),
    ("median", "VIX 12m median", "=INDEX(Readings!$I:$I,{last})"),
    ("vix_chg", "VIX 1m change", "=INDEX(Readings!$J:$J,{last})"),
    ("oas", "IG OAS (bp)", "=INDEX(Readings!$B:$B,{last})"),
    ("credit_chg", "Credit 3m change", "=INDEX(Readings!$K:$K,{last})"),
    ("vol", "Vol regime", "=INDEX(Readings!$N:$N,{last})"),
    ("nick", "Regime", "=INDEX(Readings!$O:$O,{last})"),
    ("credit", "Credit", "=INDEX(Readings!$P:$P,{last})"),
    ("hmm", "HMM state (input)", '=IF(INDEX(Readings!$E:$E,{last})="","",INDEX(Readings!$E:$E,{last}))'),
    ("p_calm", "P(Calm)", "=INDEX(Readings!$F:$F,{last})"),
    ("row", "Playbook row", "=INDEX(Readings!$S:$S,{last})"),
    ("prev_date", "Previous month-end", "=INDEX(Readings!$A:$A,{last}-1)"),
    ("prev_vix", "Previous VIX", "=INDEX(Readings!$H:$H,{last}-1)"),
    ("prev_row", "Previous playbook row", "=INDEX(Readings!$S:$S,{last}-1)"),
    ("oas_2", "IG OAS two month-ends back", "=INDEX(Readings!$B:$B,{last}-2)"),
    ("oas_3", "IG OAS three month-ends back", "=INDEX(Readings!$B:$B,{last}-3)"),
    ("hmm_calm", "HMM reads Calm", '=OR({hmm}="Calm",AND({hmm}="",{vix}<20))'),
    ("agree", "HMM and VIX ≥ 20 agree", '=IF({hmm}="","proxy only",IF(({hmm}="Calm")=({vix}<20),"agree","disagree"))'),
    ("call", "Action", _lookup("C")),
    ("trigger", "Trigger", _lookup("D")),
    ("avoid", "Avoid", _lookup("F")),
    ("confidence", "Confidence", _lookup("G")),
    ("months", "Months", _lookup("H")),
    ("vix_last", "Last row on VIX daily", "=MATCH(9.99E+307,'VIX daily'!$A:$A)"),
]
STATIC = [("scenario", "Scenario (from the notebook)"), ("built", "Notebook run"),
          ("scenario_date", "Scenario month-end")]
ROW = {key: i + 2 for i, key in enumerate([k for k, _, _ in CALC] + [k for k, _ in STATIC])}
REF = {key: f"$B${r}" for key, r in ROW.items()}


def _calc(wb, scenario: str, scenario_date: pd.Timestamp, built: str):
    ws = wb.create_sheet("Calc")
    _put(ws, "A1", "Helper cells for the Monitor tab. Formulas only; nothing to edit here.", _font(10, True, MUTED))
    for key, label, formula in CALC:
        r = ROW[key]
        ws[f"A{r}"], ws[f"B{r}"] = label, formula.format(**REF)
        ws[f"A{r}"].font = _font(10, color=MUTED)
    for key, value in (("scenario", scenario), ("built", built), ("scenario_date", scenario_date.to_pydatetime())):
        r = ROW[key]
        ws[f"A{r}"], ws[f"B{r}"] = dict(STATIC)[key], value
        ws[f"A{r}"].font = _font(10, color=MUTED)
        ws[f"B{r}"].font = _font(10, color=INPUT)
    for key in ("date", "prev_date", "scenario_date"):
        ws[REF[key].replace("$", "")].number_format = "d mmm yyyy"

    ws["D1"], ws["E1"] = "Series", "Sharpe"
    for k, asset in enumerate(rg.ASSETS, start=2):
        ws[f"D{k}"] = "S&P 500" if asset == rg.BENCHMARK else asset
        ws[f"E{k}"] = f'=IFERROR(INDEX(Evidence!$H:$H,MATCH({REF["row"]}&"|"&"{asset}",Evidence!$A:$A,0)),0)'
        ws[f"E{k}"].number_format = "0.00"

    ws["G1"], ws["H1"], ws["I1"] = f"Last {HISTORY} month-ends", "Playbook row", "Label"
    for k in range(1, HISTORY + 1):
        r, at = k + 1, f"{REF['last']}-{HISTORY - k}"
        ws[f"G{r}"] = f"=INDEX(Readings!$A:$A,{at})"
        ws[f"G{r}"].number_format = "mmm yy"
        ws[f"H{r}"] = f"=INDEX(Readings!$S:$S,{at})"
        ws[f"I{r}"] = (f'=IF(H{r}="Stress, false alarm","Stress*",IF(H{r}="Calm, credit widening","Calm†",'
                       f'IF(H{r}="Stress, confirmed","Stress",H{r})))')

    for col, head in zip("KLMNO", ["Month-end", "Credit 3m change", "Widening", "Tightening", "P(not Calm)"]):
        ws[f"{col}1"] = head
    for k in range(1, MONTHLY_POINTS + 1):
        r, at = k + 1, f"{REF['last']}-{MONTHLY_POINTS - k}"
        ws[f"K{r}"] = f"=INDEX(Readings!$A:$A,{at})"
        ws[f"K{r}"].number_format = "mmm yy"
        ws[f"L{r}"] = f"=INDEX(Readings!$K:$K,{at})"
        ws[f"M{r}"] = f"=IF(ISNUMBER(L{r}),MAX(L{r},0),NA())"
        ws[f"N{r}"] = f"=IF(ISNUMBER(L{r}),MIN(L{r},0),NA())"
        ws[f"O{r}"] = f"=IF(ISNUMBER(INDEX(Readings!$F:$F,{at})),1-INDEX(Readings!$F:$F,{at}),NA())"

    d, v = f"'VIX daily'!$A$2:$A${VIX_LAST_ROW}", f"'VIX daily'!$B$2:$B${VIX_LAST_ROW}"
    for col, head in zip("QRS", ["Date", "VIX", "12-month median"]):
        ws[f"{col}1"] = head
    for k in range(1, DAILY_POINTS + 1):
        r, at = k + 1, f"{REF['vix_last']}-{DAILY_POINTS - k}"
        ws[f"Q{r}"] = f"=INDEX('VIX daily'!$A:$A,{at})"
        ws[f"Q{r}"].number_format = "d mmm yy"
        ws[f"R{r}"] = f"=INDEX('VIX daily'!$B:$B,{at})"
        ws[f"S{r}"] = ArrayFormula(f"S{r}", f"=MEDIAN(IF(({d}>Q{r}-365)*({d}<=Q{r}),{v}))")
    _widths(ws, {"A": 30, "B": 26, "D": 9, "E": 8, "G": 18, "H": 22, "I": 10, "K": 11, "L": 9, "M": 9, "N": 10,
                 "O": 11, "Q": 11, "R": 8, "S": 10})


def _band(ws, rng, color, width="thin"):
    """Bottom border across a range, used as a section rule."""
    for row in ws[rng]:
        for cell in row:
            cell.border = Border(bottom=Side(style=width, color=color))


def _dashboard(ws, months: dict[str, int], footer: str):
    c = lambda key: f"Calc!{REF[key]}"  # noqa: E731
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 90
    _widths(ws, {"A": 2, **{get_column_letter(k): 9.5 for k in range(2, 18)}, "R": 2})
    heights = {1: 6, 2: 28, 3: 15, 4: 6, 5: 18, 6: 24, 7: 24, 8: 18, 9: 16, 10: 10, 11: 14, 12: 26, 13: 14, 14: 18,
               15: 8, 16: 14, 25: 10, 26: 18, 27: 16, 34: 10, 35: 18, 36: 13, 37: 20, 38: 8, 39: 13}
    heights.update({r: 16 for r in range(17, 25)})
    heights.update({r: 20 for r in range(28, 34)})
    for r, h in heights.items():
        ws.row_dimensions[r].height = h

    _put(ws, "B2:J2", "REGIME MONITOR", _font(22, True), align=LEFT)
    _put(ws, "K2:Q2", f'="Call for "&TEXT(EDATE({c("date")},1),"mmmm yyyy")', _font(16, True), align=RIGHT)
    _put(ws, "B3:J3", "Option strategies through market regimes  ·  RSM434 Group 5", _font(10, color=MUTED), align=LEFT)
    _put(ws, "K3:Q3", f'="Month-end "&TEXT({c("date")},"d mmm yyyy")', _font(10, color=MUTED), align=RIGHT)
    _band(ws, "B4:Q4", INK, "medium")

    tile = _fill(GREY)
    _put(ws, "B5:F7", f'=UPPER({c("nick")})', _font(30, True, "FFFFFF"), tile, CENTER)
    _put(ws, "B8:F8", f'={c("vol")}&"   ·   credit "&LOWER({c("credit")})', _font(11, False, "FFFFFF"), tile, CENTER)
    _put(ws, "B9:F9", f'="Last month: "&{c("prev_row")}', _font(9, color=MUTED), align=LEFT)
    for nick, color in NICK_FILL.items():
        ws.conditional_formatting.add("B5:F8", FormulaRule(formula=[f'$B$5="{nick.upper()}"'], fill=_cf_fill(color)))

    _put(ws, "G5:N5", "THE CALL", _font(9, True, MUTED), align=LEFT)
    _put(ws, "O5:Q5", f'=UPPER({c("confidence")})&" CONFIDENCE"', _font(9, True, "FFFFFF"), _fill(GREY), CENTER)
    for conf, color in CONF_FILL.items():
        ws.conditional_formatting.add("O5:Q5", FormulaRule(formula=[f'LEFT($O$5,{len(conf)})="{conf.upper()}"'],
                                                           fill=_cf_fill(color)))
    _put(ws, "G6:Q7", f'={c("call")}', _font(22, True), align=LEFT)
    _put(ws, "G8:Q8", f'="Trigger:  "&{c("trigger")}', _font(11), align=LEFT)
    _put(ws, "G9:Q9", f'="Avoid:  "&{c("avoid")}', _font(10, color=MUTED), align=LEFT)

    cards = [
        ("B", "E", "VIX vs 12-month median", f'=TEXT({c("vix")},"0.00")&"  vs  "&TEXT({c("median")},"0.00")',
         f'="Gap "&TEXT({c("vix")}-{c("median")},"+0.00;-0.00")', f'=IF({c("vix")}>{c("median")},"HIGH","LOW")'),
        ("F", "I", "VIX 1-month change", f'=TEXT({c("vix_chg")},"+0.00;-0.00;0.00")',
         f'="From "&TEXT({c("prev_vix")},"0.00")&" on "&TEXT({c("prev_date")},"d mmm")',
         f'=IF({c("vix_chg")}>0,"RISING","FALLING")'),
        ("J", "M", "IG spread 3-month change", f'=TEXT({c("credit_chg")},"+0;-0;0")&" bp"',
         f'=TEXT({c("oas")},"0")&" bp, from "&TEXT({c("oas_3")},"0")',
         f'=IF({c("credit_chg")}>0,"WIDENING","TIGHTENING")'),
        ("N", "Q", "HMM state", f'=IF({c("hmm")}<>"",{c("hmm")},"Proxy")',
         f'=IF({c("hmm")}<>"","P(Calm) "&TEXT({c("p_calm")},"0.00"),"VIX ≥ 20 rule")'
         f'&IF({c("agree")}="disagree","  ·  VIX ≥ 20 disagrees","")',
         f'=IF({c("hmm_calm")},"CALM","NOT CALM")'),
    ]
    for a, b, label, value, sub, chip in cards:
        _band(ws, f"{a}10:{b}10", LINE)
        _put(ws, f"{a}11:{b}11", label.upper(), _font(9, True, MUTED), align=LEFT)
        _put(ws, f"{a}12:{b}12", value, _font(20, True), align=LEFT)
        _put(ws, f"{a}13:{b}13", sub, _font(9, color=MUTED), align=LEFT)
        _put(ws, f"{a}14:{b}14", chip, _font(10, True, "FFFFFF"), _fill(GREY), CENTER)
        for word, color in (("HIGH", RED), ("RISING", RED), ("WIDENING", RED), ("NOT CALM", RED),
                            ("LOW", GREEN), ("FALLING", GREEN), ("TIGHTENING", GREEN), ("CALM", GREEN)):
            ws.conditional_formatting.add(f"{a}14:{b}14", FormulaRule(formula=[f'${a}$14="{word}"'],
                                                                      fill=_cf_fill(color)))

    for rng, title in (("B16:I16", "VIX, DAILY   ·   dashed: 12-month median"),
                       ("J16:M16", "IG SPREAD, 3-MONTH CHANGE (BP)"),
                       ("N16:Q16", "HMM: PROBABILITY NOT CALM")):
        _put(ws, rng, title, _font(8, True, MUTED), align=LEFT)

    _put(ws, "B26:F26", "GRID", _font(10, True), align=LEFT)
    _put(ws, "G26:L26", f'="SHARPE AFTER THIS READING   ·   "&{c("months")}&" MONTHS"', _font(10, True), align=LEFT)
    _put(ws, "M26:Q26", "NEXT MONTH-END", _font(10, True), align=LEFT)
    for rng in ("B26:F26", "G26:L26", "M26:Q26"):
        _band(ws, rng, INK)

    _put(ws, "C27:D27", "VIX rising ↑", _font(8, True, MUTED), align=CENTER)
    _put(ws, "E27:F27", "VIX falling ↓", _font(8, True, MUTED), align=CENTER)
    _put(ws, "B28:B30", "Above median", _font(8, True, MUTED), align=CENTER)
    _put(ws, "B31:B33", "At or below", _font(8, True, MUTED), align=CENTER)
    blocks = [("C", "D", 28, "Stress", "High/Rising", "PPUT if confirmed"),
              ("E", "F", 28, "Recovery", "High/Falling", "Stay near the S&P"),
              ("C", "D", 31, "Waking up", "Low/Rising", "Stay near the S&P"),
              ("E", "F", 31, "Calm", "Low/Falling", "Sell premium")]
    white = Side(style="medium", color="FFFFFF")
    for a, b, top, nick, grid, line in blocks:
        base = _fill(TILE)
        _put(ws, f"{a}{top}:{b}{top}", nick.upper(), _font(10, True), base, CENTER)
        _put(ws, f"{a}{top + 1}:{b}{top + 1}", f"{grid}  ·  {months[nick]} mo", _font(8), base, CENTER)
        _put(ws, f"{a}{top + 2}:{b}{top + 2}", line, _font(9), base, CENTER)
        ws.conditional_formatting.add(f"{a}{top}:{b}{top + 2}", FormulaRule(
            formula=[f'$B$5="{nick.upper()}"'], fill=_cf_fill(NICK_FILL[nick]), font=Font(color="FFFFFF", bold=True)))
        for r in range(top, top + 3):
            for col in (ord(a) - 64, ord(b) - 64):
                ws.cell(r, col).border = Border(left=white, right=white, top=white if r == top else None,
                                                bottom=white if r == top + 2 else None)

    for r, label, formula in ((27, "Rising if VIX >", f'=TEXT({c("vix")},"0.00")'),
                              (28, "High if VIX >", f'=TEXT({c("median")},"0.00")'),
                              (29, "Widening if OAS >", f'=TEXT({c("oas_2")},"0")&" bp"')):
        _put(ws, f"M{r}:O{r}", label, _font(9, color=MUTED), align=LEFT)
        _put(ws, f"P{r}:Q{r}", formula, _font(11, True), align=RIGHT)
        _band(ws, f"M{r}:Q{r}", LINE)
    fresh = f'{c("scenario_date")}={c("date")}'
    _put(ws, "M30:Q30", f'=IF({fresh},"WITH THE HMM","HMM SCENARIO NOT REFRESHED")', _font(8, True, MUTED), align=LEFT)
    _put(ws, "M31:Q33", f'=IF({fresh},{c("scenario")},"Re-run the notebook for this month-end.")', _font(10, True),
         align=TOP_LEFT)

    _put(ws, "B35:Q35", f"LAST {HISTORY} MONTH-ENDS        * false alarm        † credit widening", _font(10, True),
         align=LEFT)
    _band(ws, "B35:Q35", INK)
    for k in range(HISTORY):
        col = get_column_letter(2 + k)
        _put(ws, f"{col}36", f"=Calc!$G${k + 2}", _font(8, color=MUTED), align=CENTER, fmt="mmm yy")
        _put(ws, f"{col}37", f"=Calc!$I${k + 2}", _font(9, True, "FFFFFF"), _fill(GREY), CENTER,
             border=Border(left=Side(style="thin", color="FFFFFF"), right=Side(style="thin", color="FFFFFF")))
    for nick, color in NICK_FILL.items():
        ws.conditional_formatting.add("B37:Q37", FormulaRule(formula=[f'LEFT(B37,4)="{nick[:4]}"'], fill=_cf_fill(color)))

    _put(ws, "B39:Q39", footer, _font(8, color=MUTED), align=LEFT)

    ws.print_area = "A1:R39"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.horizontalCentered = True
    ws.page_margins.left = ws.page_margins.right = 0.3
    ws.page_margins.top = ws.page_margins.bottom = 0.4


# ---------------------------------------------------------------- charts

COL_PX = 66  # a 9.5-wide column at Calibri 11


def _size(cols: int, points: float) -> tuple[float, float]:
    """Chart size in cm that fits inside `cols` dashboard columns and `points` of row height."""
    return (cols * COL_PX - 8) / 96 * 2.54, (points - 4) / 72 * 2.54


def _text_props(size: int):
    from openpyxl.chart.text import RichText
    from openpyxl.drawing.text import CharacterProperties, Paragraph, ParagraphProperties

    props = CharacterProperties(sz=size * 100, solidFill=MUTED)
    return RichText(p=[Paragraph(pPr=ParagraphProperties(defRPr=props), endParaRPr=props)])


def _frame(chart, size: tuple[float, float], date_unit: str | None = None, major_months: int = 6):
    """Shared look: no border or legend, small grey axis text, light gridlines, optional date axis."""
    from openpyxl.chart.axis import ChartLines, DateAxis
    from openpyxl.chart.shapes import GraphicalProperties
    from openpyxl.drawing.line import LineProperties

    if date_unit:
        chart.x_axis = DateAxis(crossAx=100, baseTimeUnit=date_unit, majorTimeUnit="months", majorUnit=major_months)
        chart.x_axis.number_format = "mmm yy"
        chart.y_axis.crossAx = 500
    chart.width, chart.height = size
    chart.legend = None
    chart.roundedCorners = False
    chart.visible_cells_only = False
    chart.graphical_properties = GraphicalProperties(ln=LineProperties(noFill=True))
    for axis in (chart.x_axis, chart.y_axis):
        axis.delete = False
        axis.txPr = _text_props(7)
    chart.x_axis.tickLblPos = "low"
    chart.y_axis.majorGridlines = ChartLines(spPr=GraphicalProperties(ln=LineProperties(solidFill=LINE)))


def _line(series, color: str, width_pt: float, dash: str | None = None):
    series.graphicalProperties.line.solidFill = color
    series.graphicalProperties.line.width = int(width_pt * 12700)
    if dash:
        series.graphicalProperties.line.dashStyle = dash
    series.marker.symbol = "none"
    series.smooth = False


def _charts(ws):
    from openpyxl.chart import AreaChart, LineChart

    calc = ws.parent["Calc"]
    daily_rows, monthly_rows = 1 + DAILY_POINTS, 1 + MONTHLY_POINTS
    chart_pts = 8 * 16

    vix = LineChart()
    for col in (18, 19):
        vix.add_data(Reference(calc, min_col=col, min_row=1, max_row=daily_rows), titles_from_data=True)
    vix.set_categories(Reference(calc, min_col=17, min_row=2, max_row=daily_rows))
    _frame(vix, _size(8, chart_pts), "days", 3)
    _line(vix.series[0], INK, 1.0)
    _line(vix.series[1], "6B4C9A", 1.75, "dash")
    vix.y_axis.number_format = "0"
    vix.y_axis.scaling.min = 10
    ws.add_chart(vix, "B17")

    credit = BarChart()
    credit.type, credit.grouping, credit.overlap, credit.gapWidth = "col", "clustered", 100, 30
    for col, color in ((13, RED), (14, "4393C3")):
        credit.add_data(Reference(calc, min_col=col, min_row=1, max_row=monthly_rows), titles_from_data=True)
        s = credit.series[-1]
        s.graphicalProperties.solidFill = color
        s.graphicalProperties.line.noFill = True
        s.invertIfNegative = False
    credit.set_categories(Reference(calc, min_col=11, min_row=2, max_row=monthly_rows))
    _frame(credit, _size(4, chart_pts), "months", 12)
    credit.y_axis.number_format = "0"
    ws.add_chart(credit, "J17")

    hmm = AreaChart()
    hmm.add_data(Reference(calc, min_col=15, min_row=1, max_row=monthly_rows), titles_from_data=True)
    hmm.set_categories(Reference(calc, min_col=11, min_row=2, max_row=monthly_rows))
    hmm.series[0].graphicalProperties.solidFill = "E8B4AE"
    hmm.series[0].graphicalProperties.line.solidFill = RED
    _frame(hmm, _size(4, chart_pts), "months", 12)
    hmm.y_axis.scaling.min, hmm.y_axis.scaling.max, hmm.y_axis.majorUnit = 0, 1, 0.5
    hmm.y_axis.number_format = "0%"
    ws.add_chart(hmm, "N17")

    sharpe = BarChart()
    sharpe.type = "bar"
    sharpe.add_data(Reference(calc, min_col=5, min_row=1, max_row=1 + len(rg.ASSETS)), titles_from_data=True)
    sharpe.set_categories(Reference(calc, min_col=4, min_row=2, max_row=1 + len(rg.ASSETS)))
    series = sharpe.series[0]
    series.invertIfNegative = False
    for i, asset in enumerate(rg.ASSETS):
        pt = DataPoint(idx=i, invertIfNegative=False)
        pt.graphicalProperties.solidFill = rg.STRATEGY_COLORS[asset].lstrip("#")
        pt.graphicalProperties.line.solidFill = rg.STRATEGY_COLORS[asset].lstrip("#")
        series.dPt.append(pt)
    labels = DataLabelList()
    labels.showVal, labels.showSerName, labels.showCatName, labels.showLegendKey = True, False, False, False
    labels.numFmt, labels.position = "0.00", "outEnd"
    labels.txPr = _text_props(7)
    series.dLbls = labels
    sharpe.gapWidth = 40
    _frame(sharpe, _size(6, 16 + 6 * 20))
    sharpe.x_axis.scaling.orientation = "maxMin"
    sharpe.y_axis.crosses = "max"
    sharpe.y_axis.number_format = "0.0"
    sharpe.y_axis.majorGridlines = None
    ws.add_chart(sharpe, "G27")


def build(path: Path, daily: pd.DataFrame, readings: pd.DataFrame, states: pd.DataFrame, playbook: pd.DataFrame,
          metrics: pd.DataFrame, stability: pd.DataFrame, months: dict[str, int], scenario: str, info: dict) -> Path:
    """Write the monitor workbook. `readings` must carry dgs2/dgs5 columns (the yields used at each month-end)."""
    built = f"{datetime.now():%d %b %Y %H:%M}"
    notes = {}
    if info.get("credit_extended_to") is not None:
        for t in readings.index[readings.index > info["bloomberg_last"]]:
            notes[t] = f"Credit: LUACOAS to {info['bloomberg_last']:%d %b}, then ICE BofA daily change"
    footer = (f"Evidence: Sep 2008 to Oct 2026, 218 months. Sharpe is excess over T-bills. The indices are hypothetical, "
              f"with no costs. Sources and update steps: Notes tab. Built {built}.")

    wb = Workbook()
    ws = wb.active
    ws.title = "Monitor"
    ws.sheet_properties.tabColor = INK
    _playbook(wb, playbook)
    _evidence(wb, metrics, stability)
    _readings(wb, readings, states, notes)
    _vix_daily(wb, daily)
    _notes(wb, info, built)
    _calc(wb, scenario, readings.index[-1], built)
    _dashboard(ws, months, footer)
    _charts(ws)
    wb.calculation.fullCalcOnLoad = True
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
