import math
import sqlite3
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Dict, Tuple

import pandas as pd
import streamlit as st

APP_TITLE = "Green Bay Packaging – Tulsa Plant Simulator"

# ---------------------------
# Storage (SQLite, in-app)
# ---------------------------
DB_PATH = "sim.db"

def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS teams(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE,
            name TEXT,
            instructor_mode INTEGER DEFAULT 0,
            created_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_id INTEGER,
            username TEXT,
            role TEXT,
            created_at TEXT,
            FOREIGN KEY(team_id) REFERENCES teams(id)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scenarios(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_id INTEGER,
            name TEXT,
            r1_choice TEXT,
            r2_choice TEXT,
            r3_choice TEXT,
            rules_mode TEXT,
            assumptions_json TEXT,
            committed_by TEXT,
            created_at TEXT,
            FOREIGN KEY(team_id) REFERENCES teams(id)
        )
    """)
    return conn

def upsert_team(conn, code: str, name: str, instructor_mode: bool=False):
    now = datetime.utcnow().isoformat()
    try:
        conn.execute("INSERT INTO teams(code,name,instructor_mode,created_at) VALUES(?,?,?,?)",
                     (code, name, 1 if instructor_mode else 0, now))
        conn.commit()
    except sqlite3.IntegrityError:
        pass

def get_team(conn, code: str):
    cur = conn.execute("SELECT id, code, name, instructor_mode FROM teams WHERE code=?", (code,))
    row = cur.fetchone()
    return row

def add_user(conn, team_id: int, username: str, role: str):
    now = datetime.utcnow().isoformat()
    conn.execute("INSERT INTO users(team_id,username,role,created_at) VALUES(?,?,?,?)",
                 (team_id, username, role, now))
    conn.commit()

def list_users(conn, team_id: int):
    cur = conn.execute("SELECT username, role, created_at FROM users WHERE team_id=? ORDER BY created_at ASC", (team_id,))
    return cur.fetchall()

def save_scenario(conn, team_id: int, name: str, r1: str, r2: str, r3: str, rules_mode: str, assumptions_json: str, by: str):
    now = datetime.utcnow().isoformat()
    conn.execute("""INSERT INTO scenarios(team_id,name,r1_choice,r2_choice,r3_choice,rules_mode,assumptions_json,committed_by,created_at)
                    VALUES(?,?,?,?,?,?,?,?,?)""",
                 (team_id, name, r1, r2, r3, rules_mode, assumptions_json, by, now))
    conn.commit()

def list_scenarios(conn, team_id: int):
    cur = conn.execute("""SELECT name, r1_choice, r2_choice, r3_choice, rules_mode, committed_by, created_at
                          FROM scenarios WHERE team_id=? ORDER BY created_at DESC""", (team_id,))
    cols = ["Scenario", "Round 1", "Round 2", "Round 3", "Rules Mode", "Committed By", "Created (UTC)"]
    return pd.DataFrame(cur.fetchall(), columns=cols)

# ---------------------------
# Simulation Core
# ---------------------------
@dataclass
class Baseline:
    sp: float = 5.00
    dm: float = 2.00
    dl: float = 1.00
    vmoh: float = 0.50
    fixed_moh: int = 1_000_000
    fixed_sga: int = 500_000
    volume: int = 1_000_000

    def unit_vc(self) -> float:
        return self.dm + self.dl + self.vmoh

R1_OPTIONS = {
    "New Equipment": "Increase Fixed MOH +$500k; improve efficiency: -$0.10 variable cost/unit.",
    "Eco-Friendly Materials": "DM +$0.20/unit; Sales volume +10%.",
    "Training Program": "Fixed SG&A +$100k; DL drops to $0.95/unit."
}
R2_OPTIONS = {
    "Lower Price for Volume": "Price to $4.50 (or −$0.50); volume +15%.",
    "Premium Custom Boxes": "DM +$0.15; price +10% (to $5.50); volume −5%.",
    "Maintain Current Pricing": "No change."
}
R3_OPTIONS = {
    "Absorb the Cost": "Mandatory DM +$0.10; no response action.",
    "Raise Price by $0.15 (−5% volume)": "Offset cost increase + cushion; lose 5% customers.",
    "Cut SG&A by $200k": "Immediate fixed SG&A savings."
}

def clamp_floor(x: float, floor: float = 0.0) -> float:
    return x if x >= floor else floor

@dataclass
class State:
    sp: float
    dm: float
    dl: float
    vmoh: float
    fixed_moh: float
    fixed_sga: float
    volume: float

def apply_rounds(b: Baseline, r1: str, r2: str, r3: str, compound: bool) -> Tuple[State, State, State]:
    # start from baseline
    s1 = State(b.sp, b.dm, b.dl, b.vmoh, b.fixed_moh, b.fixed_sga, b.volume)

    # ---------- Round 1 ----------
    if r1 == "New Equipment":
        s1.fixed_moh += 500_000
        # reduce total variable per unit by $0.10 via vmoh channel
        s1.vmoh = clamp_floor(s1.vmoh - 0.10)
    elif r1 == "Eco-Friendly Materials":
        s1.dm += 0.20
        s1.volume = int(round(b.volume * 1.10)) if compound else 1_100_000
    elif r1 == "Training Program":
        s1.fixed_sga += 100_000
        s1.dl = 0.95  # per spec

    # ---------- Round 2 ----------
    s2 = State(*asdict(s1).values())
    if r2 == "Lower Price for Volume":
        if compound:
            s2.sp = clamp_floor(s2.sp - 0.50)
            s2.volume = int(round(s2.volume * 1.15))
        else:
            s2.sp = 4.50
            s2.volume = 1_150_000
    elif r2 == "Premium Custom Boxes":
        s2.dm += 0.15
        if compound:
            s2.sp = s2.sp * 1.10
            s2.volume = int(round(s2.volume * 0.95))
        else:
            s2.sp = 5.50
            s2.volume = 950_000
    # Maintain: no change

    # ---------- Round 3 ----------
    s3 = State(*asdict(s2).values())

    # Mandatory input cost increase (all scenarios)
    s3.dm += 0.10

    if r3 == "Absorb the Cost":
        pass
    elif r3 == "Raise Price by $0.15 (−5% volume)":
        s3.sp += 0.15
        s3.volume = int(round(s3.volume * 0.95))
    elif r3 == "Cut SG&A by $200k":
        s3.fixed_sga = clamp_floor(s3.fixed_sga - 200_000)

    return s1, s2, s3

def cvp(state: State) -> Dict[str, float]:
    unit_vc = clamp_floor(state.dm) + clamp_floor(state.dl) + clamp_floor(state.vmoh)
    cm_unit = state.sp - unit_vc
    cm_ratio = (cm_unit / state.sp) if state.sp > 0 else 0.0
    revenue = state.sp * state.volume
    var_costs = unit_vc * state.volume
    total_cm = revenue - var_costs
    fixed = state.fixed_moh + state.fixed_sga
    net_income = total_cm - fixed
    if cm_unit > 0:
        be_units = fixed / cm_unit
        be_rev = be_units * state.sp
    else:
        be_units, be_rev = math.inf, math.inf
    mos_units = state.volume - be_units if be_units != math.inf else math.nan
    mos_pct = (mos_units / state.volume) if state.volume and be_units != math.inf else math.nan
    dol = (total_cm / net_income) if net_income > 0 else math.nan

    return dict(
        unit_vc=unit_vc, cm_unit=cm_unit, cm_ratio=cm_ratio,
        revenue=revenue, var_costs=var_costs, total_cm=total_cm,
        fixed=fixed, net_income=net_income, be_units=be_units, be_rev=be_rev,
        mos_units=mos_units, mos_pct=mos_pct, dol=dol
    )

def kpi_block(title: str, st_obj: State, cvp_dict: Dict[str, float]):
    cols = st.columns(4)
    cols[0].metric("Price (SP)", f"${st_obj.sp:,.2f}")
    cols[1].metric("Unit VC", f"${cvp_dict['unit_vc']:,.2f}")
    cols[2].metric("Unit CM", f"${cvp_dict['cm_unit']:,.2f}")
    cols[3].metric("CM Ratio", f"{cvp_dict['cm_ratio']*100:,.1f}%")

    cols2 = st.columns(4)
    cols2[0].metric("Volume (Units)", f"{int(st_obj.volume):,}")
    cols2[1].metric("Revenue", f"${cvp_dict['revenue']:,.0f}")
    cols2[2].metric("Fixed Costs", f"${cvp_dict['fixed']:,.0f}")
    ni_color = "normal"
    cols2[3].metric("Net Income", f"${cvp_dict['net_income']:,.0f}")

    cols3 = st.columns(4)
    be_units_display = "∞" if math.isinf(cvp_dict["be_units"]) else f"{int(cvp_dict['be_units']):,}"
    be_rev_display = "∞" if math.isinf(cvp_dict["be_rev"]) else f"${cvp_dict['be_rev']:,.0f}"
    mos_units_display = "-" if math.isnan(cvp_dict["mos_units"]) else f"{int(cvp_dict['mos_units']):,}"
    mos_pct_display = "-" if math.isnan(cvp_dict["mos_pct"]) else f"{cvp_dict['mos_pct']*100:,.1f}%"
    cols3[0].metric("Break-even Units", be_units_display)
    cols3[1].metric("Break-even Revenue", be_rev_display)
    cols3[2].metric("Margin of Safety (Units)", mos_units_display)
    cols3[3].metric("Margin of Safety (%)", mos_pct_display)

# ---------------------------
# UI
# ---------------------------
st.set_page_config(page_title=APP_TITLE, page_icon="📦", layout="wide")
st.title(APP_TITLE)
st.caption("Three rounds of cross-functional decisions. KPIs update instantly. Plan → Compare → Commit.")

if "conn" not in st.session_state:
    st.session_state.conn = get_conn()
conn = st.session_state.conn

with st.sidebar:
    st.header("Class / Team")
    mode = st.radio("Mode", ["Solo (no DB)", "Team Mode (SQLite)"], help="Solo keeps everything local to your session. Team Mode lets groups join with a shared code and commit scenarios.")
    team_id = None
    username = None
    role = None

    if mode == "Team Mode (SQLite)":
        colA, colB = st.columns([1, 1])
        with colA:
            team_code = st.text_input("Team Code", placeholder="e.g., TULSA-01")
        with colB:
            team_name = st.text_input("Team Name", placeholder="e.g., Team Corrugators")

        create = st.button("Create / Join Team")
        if create and team_code:
            upsert_team(conn, team_code.strip(), (team_name or team_code).strip())
            st.session_state.team = get_team(conn, team_code.strip())

        if "team" in st.session_state and st.session_state.team:
            team_id = st.session_state.team[0]
            st.success(f"Team: {st.session_state.team[2]} (code: {st.session_state.team[1]})")
            col1, col2 = st.columns(2)
            with col1:
                username = st.text_input("Your Name", placeholder="e.g., Alex Chen")
            with col2:
                role = st.selectbox("Role", ["Operations Manager", "Marketing & Sales Manager", "Sustainability Manager", "Human Resources Manager", "Finance/Accounting Manager"], index=4)
            if st.button("Join Team") and username:
                add_user(conn, team_id, username.strip(), role)
                st.success("Joined team!")

            if team_id:
                st.markdown("**Team Roster**")
                roster = list_users(conn, team_id)
                if roster:
                    st.table(pd.DataFrame(roster, columns=["Name", "Role", "Joined (UTC)"]))

    st.header("Assumptions")
    st.write("**Rules for changes**")
    rules_mode = st.radio(
        "How to apply option numbers?",
        ["Compound changes across rounds", "Use absolute numbers shown in options"],
        help="Compound: volume/price % stack across rounds. Absolute: use the specific numbers in parentheses each time."
    )
    compound = (rules_mode == "Compound changes across rounds")

    st.write("**Instructor overrides (optional)**")
    with st.expander("Baseline & toggles"):
        sp0 = st.number_input("Selling Price (SP)", value=5.00, step=0.05)
        dm0 = st.number_input("Direct Materials (DM)", value=2.00, step=0.05)
        dl0 = st.number_input("Direct Labor (DL)", value=1.00, step=0.05)
        vmoh0 = st.number_input("Variable MOH", value=0.50, step=0.05)
        f_moh0 = st.number_input("Fixed MOH", value=1_000_000, step=50_000)
        f_sga0 = st.number_input("Fixed SG&A", value=500_000, step=50_000)
        vol0 = st.number_input("Annual Sales Volume (units)", value=1_000_000, step=50_000)

baseline = Baseline(sp=sp0 if 'sp0' in locals() else 5.0,
                    dm=dm0 if 'dm0' in locals() else 2.0,
                    dl=dl0 if 'dl0' in locals() else 1.0,
                    vmoh=vmoh0 if 'vmoh0' in locals() else 0.5,
                    fixed_moh=f_moh0 if 'f_moh0' in locals() else 1_000_000,
                    fixed_sga=f_sga0 if 'f_sga0' in locals() else 500_000,
                    volume=vol0 if 'vol0' in locals() else 1_000_000)

# ---------------------------
# Scenario Planner (not committed)
# ---------------------------
st.subheader("Scenario Planner (Sandbox)")
c1, c2, c3 = st.columns(3)
with c1:
    r1_choice = st.selectbox("Round 1 – Investment & Cost Structure", list(R1_OPTIONS.keys()), help=R1_OPTIONS[list(R1_OPTIONS.keys())[0]])
with c2:
    r2_choice = st.selectbox("Round 2 – Pricing & Sales Strategy", list(R2_OPTIONS.keys()))
with c3:
    r3_choice = st.selectbox("Round 3 – Response to Mandatory DM +$0.10", list(R3_OPTIONS.keys()))

st.caption("💡 Hover each option in the sidebar for details. KPIs below update instantly as you change selections.")

s1, s2, s3 = apply_rounds(baseline, r1_choice, r2_choice, r3_choice, compound)
cvp1, cvp2, cvp3 = cvp(s1), cvp(s2), cvp(s3)

tabs = st.tabs(["Baseline", "After Round 1", "After Round 2", "Final (After Round 3)"])
with tabs[0]:
    st.write("**Baseline KPIs**")
    kpi_block("Baseline", State(baseline.sp, baseline.dm, baseline.dl, baseline.vmoh, baseline.fixed_moh, baseline.fixed_sga, baseline.volume), cvp(State(baseline.sp, baseline.dm, baseline.dl, baseline.vmoh, baseline.fixed_moh, baseline.fixed_sga, baseline.volume)))
with tabs[1]:
    kpi_block("After R1", s1, cvp1)
with tabs[2]:
    kpi_block("After R2", s2, cvp2)
with tabs[3]:
    kpi_block("Final", s3, cvp3)

# Detailed tables for students’ analysis
def state_to_row(label: str, stt: State, stats: Dict[str, float]) -> Dict[str, object]:
    return {
        "Stage": label,
        "SP": round(stt.sp, 2),
        "DM": round(stt.dm, 2),
        "DL": round(stt.dl, 2),
        "VMOH": round(stt.vmoh, 2),
        "Unit VC": round(stats["unit_vc"], 2),
        "Unit CM": round(stats["cm_unit"], 2),
        "CM Ratio": round(stats["cm_ratio"], 4),
        "Volume": int(stt.volume),
        "Revenue": round(stats["revenue"], 0),
        "Variable Costs": round(stats["var_costs"], 0),
        "Total CM": round(stats["total_cm"], 0),
        "Fixed": round(stats["fixed"], 0),
        "Net Income": round(stats["net_income"], 0)
    }

table_df = pd.DataFrame([
    state_to_row("Baseline", State(baseline.sp, baseline.dm, baseline.dl, baseline.vmoh, baseline.fixed_moh, baseline.fixed_sga, baseline.volume), cvp(State(baseline.sp, baseline.dm, baseline.dl, baseline.vmoh, baseline.fixed_moh, baseline.fixed_sga, baseline.volume))),
    state_to_row("After R1", s1, cvp1),
    state_to_row("After R2", s2, cvp2),
    state_to_row("Final (R3)", s3, cvp3),
])

st.markdown("#### Round-by-Round Financials")
st.dataframe(table_df, use_container_width=True)

csv = table_df.to_csv(index=False).encode("utf-8")
st.download_button("⬇️ Download results (CSV)", csv, file_name="tulsa_simulation_results.csv", mime="text/csv")

# ---------------------------
# Commit Scenario (Team Mode)
# ---------------------------
if mode == "Team Mode (SQLite)":
    st.subheader("Commit Scenario to Team Board")
    if "team" not in st.session_state or not st.session_state.team:
        st.info("Join or create a team in the sidebar to enable committing scenarios.")
    else:
        scenario_name = st.text_input("Scenario Name", placeholder="e.g., Eco + Premium + Price Raise")
        who = st.text_input("Your Name (for record)", value=username or "")
        assumptions = {
            "rules_mode": rules_mode,
            "r1_note": R1_OPTIONS[r1_choice],
            "r2_note": R2_OPTIONS[r2_choice],
            "r3_note": R3_OPTIONS[r3_choice],
            "baseline": asdict(baseline)
        }
        if st.button("✅ Commit to Team Board"):
            if not scenario_name:
                st.warning("Please provide a scenario name.")
            else:
                import json
                save_scenario(conn,
                              team_id=st.session_state.team[0],
                              name=scenario_name.strip(),
                              r1=r1_choice, r2=r2_choice, r3=r3_choice,
                              rules_mode=rules_mode,
                              assumptions_json=json.dumps(assumptions),
                              by=(who or "Unknown"))
                st.success("Scenario committed! See Team Board below.")

    if "team" in st.session_state and st.session_state.team:
        st.markdown("### 📋 Team Board – Committed Scenarios")
        board = list_scenarios(conn, st.session_state.team[0])
        if not board.empty:
            st.dataframe(board, use_container_width=True)
        else:
            st.info("No committed scenarios yet. Use the button above to commit your first one.")

# ---------------------------
# Help / Notes
# ---------------------------
with st.expander("How grading deliverables map to the app (for instructors)"):
    st.markdown("""
- **Individual Department Proposal (30 pts):** Students pick a role and use the **Scenario Planner** to support their recommended Round choices with CM / CVP snapshots.
- **Group Negotiation Report (35 pts):** Teams compare multiple committed scenarios on the **Team Board**, discuss trade-offs (volume vs price vs fixed/variable structure).
- **Financial Analysis (35 pts):** Use the downloadable CSV to build a clean table/Excel with **contribution margin**, **break-even**, **margin of safety**, and **final income statement** after each round.
- **Final Presentation (30 pts):** Present the chosen scenario path, KPIs, and rationale.
- **Creativity & Insight (10 pts):** Encourage toggling between **Compound** and **Absolute** rules to see how assumptions alter strategic choices (operating leverage, pricing power, sustainability branding, training effects).
""")

st.caption("Built for classroom use. Host on Streamlit Community Cloud → New app → point to this repo/file.")
