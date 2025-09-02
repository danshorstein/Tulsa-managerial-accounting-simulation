import math
import sqlite3
import json
from dataclasses import dataclass, asdict
from datetime import datetime
from typing import Dict, Tuple, Optional

import pandas as pd
import streamlit as st

APP_TITLE = "Tulsa Plant Managerial Accounting Lab (Guided)"

# =========================================================
# Persistent storage (SQLite) – simple & classroom-friendly
# =========================================================
DB_PATH = "sim.db"

def get_conn():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    # teams & users (students)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS teams(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE,
            name TEXT,
            created_at TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS students(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_id INTEGER,
            name TEXT,
            role TEXT,
            created_at TEXT,
            FOREIGN KEY(team_id) REFERENCES teams(id)
        )
    """)
    # a "run" is one guided attempt by one student
    conn.execute("""
        CREATE TABLE IF NOT EXISTS runs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_id INTEGER,
            student_id INTEGER,
            step INTEGER DEFAULT 0,
            r1_choice TEXT,
            r2_choice TEXT,
            r3_choice TEXT,
            compound_mode INTEGER DEFAULT 1,
            created_at TEXT,
            updated_at TEXT,
            FOREIGN KEY(team_id) REFERENCES teams(id),
            FOREIGN KEY(student_id) REFERENCES students(id)
        )
    """)
    # predictions / reflections / answers (micro-checks)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS responses(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id INTEGER,
            round_no INTEGER,          -- 0: baseline, 1..3 rounds
            phase TEXT,                -- 'predict','reflect','quiz'
            prompt_key TEXT,
            value_text TEXT,
            value_numeric REAL,
            is_correct INTEGER,
            created_at TEXT,
            FOREIGN KEY(run_id) REFERENCES runs(id)
        )
    """)
    # lightweight team votes (optional)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS votes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            team_id INTEGER,
            round_no INTEGER,
            student_id INTEGER,
            choice TEXT,
            rationale TEXT,
            created_at TEXT,
            FOREIGN KEY(team_id) REFERENCES teams(id),
            FOREIGN KEY(student_id) REFERENCES students(id)
        )
    """)
    conn.commit()
    return conn

def upsert_team(conn, code: str, name: str):
    now = datetime.utcnow().isoformat()
    try:
        conn.execute("INSERT INTO teams(code,name,created_at) VALUES(?,?,?)", (code, name or code, now))
        conn.commit()
    except sqlite3.IntegrityError:
        pass
    cur = conn.execute("SELECT id, code, name FROM teams WHERE code=?", (code,))
    return cur.fetchone()

def add_student(conn, team_id: Optional[int], name: str, role: str):
    now = datetime.utcnow().isoformat()
    conn.execute("INSERT INTO students(team_id,name,role,created_at) VALUES(?,?,?,?)",
                 (team_id, name, role, now))
    conn.commit()
    cur = conn.execute("SELECT id, team_id, name, role FROM students WHERE rowid = last_insert_rowid()")
    return cur.fetchone()

def ensure_run(conn, team_id: Optional[int], student_id: Optional[int], compound_mode: bool):
    now = datetime.utcnow().isoformat()
    conn.execute("""INSERT INTO runs(team_id, student_id, step, compound_mode, created_at, updated_at)
                    VALUES(?,?,?,?,?,?)""",
                 (team_id, student_id, 0, 1 if compound_mode else 0, now, now))
    conn.commit()
    cur = conn.execute("SELECT id, step, r1_choice, r2_choice, r3_choice, compound_mode FROM runs WHERE rowid = last_insert_rowid()")
    return cur.fetchone()

def update_run_step(conn, run_id: int, step: int):
    conn.execute("UPDATE runs SET step=?, updated_at=? WHERE id=?", (step, datetime.utcnow().isoformat(), run_id))
    conn.commit()

def update_run_choice(conn, run_id: int, round_no: int, choice: str):
    col = {1: "r1_choice", 2: "r2_choice", 3: "r3_choice"}[round_no]
    conn.execute(f"UPDATE runs SET {col}=?, updated_at=? WHERE id=?", (choice, datetime.utcnow().isoformat(), run_id))
    conn.commit()

def insert_response(conn, run_id: int, round_no: int, phase: str, prompt_key: str,
                    value_text: Optional[str]=None, value_numeric: Optional[float]=None,
                    is_correct: Optional[bool]=None):
    conn.execute("""INSERT INTO responses(run_id,round_no,phase,prompt_key,value_text,value_numeric,is_correct,created_at)
                    VALUES(?,?,?,?,?,?,?,?)""",
                 (run_id, round_no, phase, prompt_key, value_text, value_numeric,
                  None if is_correct is None else (1 if is_correct else 0),
                  datetime.utcnow().isoformat()))
    conn.commit()

def insert_vote(conn, team_id: int, round_no: int, student_id: int, choice: str, rationale: str):
    conn.execute("""INSERT INTO votes(team_id,round_no,student_id,choice,rationale,created_at)
                    VALUES(?,?,?,?,?,?)""",
                 (team_id, round_no, student_id, choice, rationale, datetime.utcnow().isoformat()))
    conn.commit()

def get_votes(conn, team_id: int, round_no: int):
    cur = conn.execute("""SELECT students.name, students.role, votes.choice, votes.rationale, votes.created_at
                          FROM votes JOIN students ON votes.student_id = students.id
                          WHERE votes.team_id=? AND votes.round_no=?
                          ORDER BY votes.created_at DESC""", (team_id, round_no))
    rows = cur.fetchall()
    if not rows: return pd.DataFrame()
    return pd.DataFrame(rows, columns=["Student", "Role", "Choice", "Rationale", "Submitted (UTC)"])

def list_team_students(conn, team_id: int):
    cur = conn.execute("SELECT name, role, created_at FROM students WHERE team_id=? ORDER BY created_at ASC", (team_id,))
    return pd.DataFrame(cur.fetchall(), columns=["Name","Role","Joined (UTC)"])

# =================
# Simulation engine
# =================
@dataclass
class Baseline:
    sp: float = 5.00
    dm: float = 2.00
    dl: float = 1.00
    vmoh: float = 0.50
    fixed_moh: int = 1_000_000
    fixed_sga: int = 500_000
    volume: int = 1_000_000

@dataclass
class State:
    sp: float
    dm: float
    dl: float
    vmoh: float
    fixed_moh: float
    fixed_sga: float
    volume: float

R1 = ["New Equipment", "Eco-Friendly Materials", "Training Program"]
R2 = ["Lower Price for Volume", "Premium Custom Boxes", "Maintain Current Pricing"]
R3 = ["Absorb the Cost", "Raise Price by $0.15 (−5% volume)", "Cut SG&A by $200k"]

R1_DESC = {
    "New Equipment": "+$500k Fixed MOH; -$0.10 variable cost/unit (via VMOH).",
    "Eco-Friendly Materials": "+$0.20 DM; +10% sales volume (or set to 1,100,000 in Absolute mode).",
    "Training Program": "+$100k Fixed SG&A; DL to $0.95/unit."
}
R2_DESC = {
    "Lower Price for Volume": "SP to $4.50 (Absolute) or −$0.50 (Compound); +15% volume (or set to 1,150,000).",
    "Premium Custom Boxes": "+$0.15 DM; +10% price (to $5.50 in Absolute); −5% volume (or set to 950,000).",
    "Maintain Current Pricing": "No change."
}
R3_DESC = {
    "Absorb the Cost": "Mandatory +$0.10 DM; no response action.",
    "Raise Price by $0.15 (−5% volume)": "Offset DM increase and add cushion; −5% volume.",
    "Cut SG&A by $200k": "Immediate fixed SG&A savings."
}

ROLE_TIPS = {
    "Operations Manager": [
        "Watch operating leverage: higher fixed costs raise break-even units.",
        "Efficiency gains that reduce unit VC can offset higher fixed MOH."
    ],
    "Marketing & Sales Manager": [
        "Price cuts lift volume—check if CM/unit falls too much.",
        "Premium strategy: higher SP and DM, but can support positioning."
    ],
    "Sustainability Manager": [
        "Eco materials raise DM; expect brand/volume effects.",
        "Sustainability can be a long-term differentiator."
    ],
    "Human Resources Manager": [
        "Training raises SG&A but can cut DL and errors.",
        "Morale & retention reduce hidden costs."
    ],
    "Finance/Accounting Manager": [
        "Track CM/unit, CM ratio, BE units, MOS, and NI each round.",
        "Small unit CM changes matter at scale."
    ]
}

def clamp_floor(x: float, floor: float = 0.0) -> float:
    return x if x >= floor else floor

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

def apply_r1(prev: State, choice: str, compound: bool, baseline: Baseline) -> State:
    s = State(**asdict(prev))
    if choice == "New Equipment":
        s.fixed_moh += 500_000
        s.vmoh = clamp_floor(s.vmoh - 0.10)
    elif choice == "Eco-Friendly Materials":
        s.dm += 0.20
        s.volume = int(round(s.volume * 1.10)) if compound else 1_100_000
    elif choice == "Training Program":
        s.fixed_sga += 100_000
        s.dl = 0.95
    return s

def apply_r2(prev: State, choice: str, compound: bool) -> State:
    s = State(**asdict(prev))
    if choice == "Lower Price for Volume":
        if compound:
            s.sp = clamp_floor(s.sp - 0.50)
            s.volume = int(round(s.volume * 1.15))
        else:
            s.sp = 4.50
            s.volume = 1_150_000
    elif choice == "Premium Custom Boxes":
        s.dm += 0.15
        if compound:
            s.sp = s.sp * 1.10
            s.volume = int(round(s.volume * 0.95))
        else:
            s.sp = 5.50
            s.volume = 950_000
    # Maintain: no change
    return s

def apply_r3(prev: State, choice: str) -> State:
    s = State(**asdict(prev))
    # mandatory DM +0.10 first
    s.dm += 0.10
    if choice == "Raise Price by $0.15 (−5% volume)":
        s.sp += 0.15
        s.volume = int(round(s.volume * 0.95))
    elif choice == "Cut SG&A by $200k":
        s.fixed_sga = clamp_floor(s.fixed_sga - 200_000)
    return s

# ============
# UI helpers
# ============
def stepper(current: int):
    labels = ["Onboard", "Baseline Check", "Round 1", "Round 2", "Round 3", "Wrap-up"]
    cols = st.columns(len(labels))
    for i, lab in enumerate(labels):
        style = "font-weight:600;" if i == current else "opacity:0.7;"
        cols[i].markdown(f"<div style='{style}'>• {lab}</div>", unsafe_allow_html=True)
    st.divider()

def kpi_block(title: str, st_obj: State, cvp_dict: Dict[str, float], reference: Optional[Dict[str, float]]=None):
    st.markdown(f"**{title}**")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Price (SP)", f"${st_obj.sp:,.2f}",
              None if reference is None else f"{st_obj.sp - reference['sp']:+.2f}")
    unit_vc = cvp_dict["unit_vc"]
    c2.metric("Unit VC", f"${unit_vc:,.2f}")
    c3.metric("Unit CM", f"${cvp_dict['cm_unit']:,.2f}")
    c4.metric("CM Ratio", f"{cvp_dict['cm_ratio']*100:,.1f}%")

    d1, d2, d3, d4 = st.columns(4)
    d1.metric("Volume", f"{int(st_obj.volume):,}")
    d2.metric("Revenue", f"${cvp_dict['revenue']:,.0f}")
    d3.metric("Fixed Costs", f"${cvp_dict['fixed']:,.0f}")
    d4.metric("Net Income", f"${cvp_dict['net_income']:,.0f}")

    e1, e2, e3, e4 = st.columns(4)
    beu = "∞" if math.isinf(cvp_dict["be_units"]) else f"{int(cvp_dict['be_units']):,}"
    ber = "∞" if math.isinf(cvp_dict["be_rev"]) else f"${cvp_dict['be_rev']:,.0f}"
    mosu = "-" if math.isnan(cvp_dict["mos_units"]) else f"{int(cvp_dict['mos_units']):,}"
    mosp = "-" if math.isnan(cvp_dict["mos_pct"]) else f"{cvp_dict['mos_pct']*100:,.1f}%"
    e1.metric("Break-even Units", beu)
    e2.metric("Break-even Revenue", ber)
    e3.metric("Margin of Safety (Units)", mosu)
    e4.metric("Margin of Safety (%)", mosp)

def role_ribbon(role: str):
    st.info(f"You are: **{role}**\n\n- " + "\n- ".join(ROLE_TIPS.get(role, [])))

def ensure_session_defaults():
    ss = st.session_state
    ss.setdefault("mode", "Solo (no DB)")
    ss.setdefault("team", None)
    ss.setdefault("student", None)
    ss.setdefault("run", None)
    ss.setdefault("step", 0)
    ss.setdefault("compound", True)
    ss.setdefault("predicted", {0: False, 1: False, 2: False, 3: False})
    ss.setdefault("reflected", {1: False, 2: False, 3: False})
    ss.setdefault("committed", {1: None, 2: None, 3: None})
    ss.setdefault("rationales", {1: "", 2: "", 3: ""})

def save_answer(conn, round_no: int, phase: str, prompt_key: str, value_text=None, value_numeric=None, is_correct=None):
    if st.session_state.mode == "Team Mode (SQLite)" and st.session_state.run:
        insert_response(conn, st.session_state.run[0], round_no, phase, prompt_key,
                        value_text=value_text, value_numeric=value_numeric, is_correct=is_correct)

# =========
# App start
# =========
st.set_page_config(page_title=APP_TITLE, page_icon="📦", layout="wide")
st.title(APP_TITLE)
st.caption("A guided, role-based lab: predict → reveal → reflect → commit, one round at a time.")

ensure_session_defaults()
conn = get_conn()

# ----------------
# Sidebar controls
# ----------------
with st.sidebar:
    st.header("Session")
    st.session_state.mode = st.radio("Mode", ["Solo (no DB)", "Team Mode (SQLite)"])
    compound_choice = st.radio("Rules for option numbers", ["Compound changes across rounds", "Use Absolute numbers provided"], index=0)
    st.session_state.compound = (compound_choice == "Compound changes across rounds")

    st.markdown("---")
    st.header("Onboard")
    team_id = None
    student_id = None
    team_df = None

    if st.session_state.mode == "Team Mode (SQLite)":
        c1, c2 = st.columns(2)
        with c1:
            team_code = st.text_input("Team Code", placeholder="e.g., TULSA-01")
        with c2:
            team_name = st.text_input("Team Name", placeholder="e.g., Team Corrugators")
        if st.button("Create / Join Team") and team_code:
            st.session_state.team = upsert_team(conn, team_code.strip(), (team_name or team_code).strip())
        if st.session_state.team:
            st.success(f"Team: {st.session_state.team[2]} (code: {st.session_state.team[1]})")
            roster = list_team_students(conn, st.session_state.team[0])
            if not roster.empty:
                st.dataframe(roster, hide_index=True, use_container_width=True)
    else:
        st.session_state.team = None  # Solo

    role = st.selectbox("Pick your role", list(ROLE_TIPS.keys()), index=4)
    name = st.text_input("Your Name", placeholder="e.g., Alex Chen")

    if st.button("Start Guided Run"):
        # create student & run (team mode) or just init (solo)
        if st.session_state.mode == "Team Mode (SQLite)":
            if not st.session_state.team or not name:
                st.warning("Join/create a team and enter your name.")
            else:
                student = add_student(conn, st.session_state.team[0], name.strip(), role)
                st.session_state.student = student
                run = ensure_run(conn, st.session_state.team[0], student[0], st.session_state.compound)
                st.session_state.run = run
                st.session_state.step = 1  # jump to Baseline Check
        else:
            st.session_state.student = (None, None, name or "Anonymous", role)
            st.session_state.run = None
            st.session_state.step = 1

# --------------
# Baseline setup
# --------------
BASE = Baseline()  # instructor could later expose overrides per section

# convenience wrapper to compute states through committed path
def compute_path_states():
    s0 = State(BASE.sp, BASE.dm, BASE.dl, BASE.vmoh, BASE.fixed_moh, BASE.fixed_sga, BASE.volume)
    s1 = s0
    if st.session_state.committed[1]:
        s1 = apply_r1(s0, st.session_state.committed[1], st.session_state.compound, BASE)
    s2 = s1
    if st.session_state.committed[2]:
        s2 = apply_r2(s1, st.session_state.committed[2], st.session_state.compound)
    s3 = s2
    if st.session_state.committed[3]:
        s3 = apply_r3(s2, st.session_state.committed[3])
    return s0, s1, s2, s3

# ===============
# Main page flow
# ===============
stepper(st.session_state.step)

# Step 0: Onboard (handled in sidebar); show short intro
if st.session_state.step == 0:
    st.subheader("Welcome")
    st.write("""
This lab simulates leadership decisions at a corrugated box plant in Tulsa.  
You’ll move **one round at a time**:
1) **Predict** effects, 2) **Reveal** KPIs, 3) **Reflect**, 4) **Commit** your choice.

When you’re ready, use the sidebar to **pick your role** and click **Start Guided Run**.
""")

# Step 1: Baseline Check – quick quiz to prime thinking
if st.session_state.step == 1:
    st.subheader("Baseline Check")
    role_ribbon(role if st.session_state.student else "Finance/Accounting Manager")

    s0 = State(BASE.sp, BASE.dm, BASE.dl, BASE.vmoh, BASE.fixed_moh, BASE.fixed_sga, BASE.volume)
    kpi_block("Baseline KPIs", s0, cvp(s0))

    with st.form("baseline_quiz"):
        st.markdown("**Quick checks** (answer to unlock the next step):")
        cm_guess = st.number_input("1) What is the current **unit contribution margin**?", step=0.01, format="%.2f")
        be_dir = st.radio("2) If CM/unit **falls** while fixed costs stay the same, break-even units will:",
                          ["Increase", "Decrease", "Stay the same"])

        submitted = st.form_submit_button("Submit answers")
        if submitted:
            true_cm = BASE.sp - (BASE.dm + BASE.dl + BASE.vmoh)  # 1.50
            is_cm_ok = abs(cm_guess - true_cm) <= 0.01
            is_be_ok = (be_dir == "Increase")
            save_answer(conn, 0, "quiz", "unit_cm", value_numeric=cm_guess, is_correct=is_cm_ok)
            save_answer(conn, 0, "quiz", "be_direction_if_cm_drops", value_text=be_dir, is_correct=is_be_ok)

            if is_cm_ok and is_be_ok:
                st.session_state.predicted[0] = True
                st.success("Nice! You’ve got the baseline mechanics.")
            else:
                st.error("Check your answers. Hint: Unit CM = SP − (DM+DL+VMOH). If CM/unit falls, fixed costs are spread over fewer dollars per unit.")

    c1, c2 = st.columns([1,1])
    with c1:
        if st.session_state.step > 0 and st.button("⬅️ Back"):
            st.session_state.step = max(0, st.session_state.step - 1)
    with c2:
        if st.session_state.predicted[0] and st.button("Next ➡️"):
            st.session_state.step = 2
            if st.session_state.run:
                update_run_step(conn, st.session_state.run[0], 2)

# A reusable round section
def round_section(round_no: int, options: list, desc_map: dict,
                  apply_fn, require_prior_commit: Optional[int]=None,
                  extra_note: Optional[str]=None):
    st.subheader(f"Round {round_no}")
    role_ribbon(st.session_state.student[3] if st.session_state.student else role)

    s0, s1, s2, s3 = compute_path_states()
    base_for_this_round = {1: s0, 2: s1, 3: s2}[round_no]

    if require_prior_commit and not st.session_state.committed[require_prior_commit]:
        st.warning(f"Please **commit Round {require_prior_commit}** before starting Round {round_no}.")
        return

    # Predict phase
    with st.form(f"predict_r{round_no}"):
        st.markdown("### 1) Predict (before seeing numbers)")
        st.markdown("Answer briefly, then we’ll reveal the KPIs for each option.")
        q1 = st.selectbox("How will **break-even units** likely move overall?", ["Increase", "Decrease", "Stay the same"], key=f"pred_be_{round_no}")
        q2 = st.selectbox("How will **net income** likely change?", ["Increase", "Decrease", "Stay the same"], key=f"pred_ni_{round_no}")
        why = st.text_area("Why? (40–80 words)", key=f"pred_why_{round_no}", placeholder="Which costs/prices/volume change? What’s your role’s perspective?")
        conf = st.slider("Confidence in your prediction", 0, 100, 60, key=f"pred_conf_{round_no}")
        submitted = st.form_submit_button("Submit prediction")
        if submitted:
            if len(why.strip()) < 40:
                st.warning("Please provide at least ~40 words for your reasoning.")
            else:
                st.session_state.predicted[round_no] = True
                # store
                save_answer(conn, round_no, "predict", "be_direction", value_text=q1)
                save_answer(conn, round_no, "predict", "ni_direction", value_text=q2)
                save_answer(conn, round_no, "predict", "why", value_text=why)
                save_answer(conn, round_no, "predict", "confidence", value_numeric=float(conf))
                st.success("Prediction captured. Scroll down to explore options.")

    # Sandbox & reveal
    if st.session_state.predicted[round_no]:
        st.markdown("### 2) Explore (sandbox)")
        st.caption("Switch between the options. Numbers are relative to your **current** state.")
        tabs = st.tabs(options)
        option_states = {}
        for i, opt in enumerate(options):
            with tabs[i]:
                # Special handling: Round 3 always has mandatory DM +0.10 inside apply_fn
                new_state = apply_fn(base_for_this_round, opt, st.session_state.compound) if round_no in (1,2) else apply_fn(base_for_this_round, opt)
                option_states[opt] = new_state
                ref = {"sp": base_for_this_round.sp}
                kpi_block(f"Option: {opt}", new_state, cvp(new_state), reference=ref)
                st.caption(desc_map[opt])

        st.markdown("### 3) Reflect")
        reflect = st.text_area("What surprised you? Would your department still support this option? (40–80 words)",
                               key=f"reflect_{round_no}")
        if st.button("Save reflection"):
            if len(reflect.strip()) < 40:
                st.warning("Please write at least ~40 words.")
            else:
                st.session_state.reflected[round_no] = True
                save_answer(conn, round_no, "reflect", "freeform", value_text=reflect)
                st.success("Reflection saved.")

        st.markdown("### 4) Commit your choice")
        choice = st.radio("Select one option to **commit** for this round:", options, key=f"commit_choice_{round_no}")
        if st.session_state.mode == "Team Mode (SQLite)" and st.session_state.student and st.session_state.team:
            with st.expander("Team vote (optional)"):
                v_rationale = st.text_area("Your brief rationale for the team", key=f"vote_{round_no}")
                v_submit = st.button("Submit vote")
                if v_submit:
                    insert_vote(conn, st.session_state.team[0], round_no, st.session_state.student[0], choice, v_rationale or "")
                    st.success("Vote submitted.")
                votes_df = get_votes(conn, st.session_state.team[0], round_no)
                if not votes_df.empty:
                    st.dataframe(votes_df, hide_index=True, use_container_width=True)

        can_commit = st.session_state.reflected[round_no] and st.session_state.predicted[round_no]
        if st.button(f"✅ Commit Round {round_no}", disabled=not can_commit):
            if not can_commit:
                st.warning("Complete the **Predict** and **Reflect** steps first.")
            else:
                st.session_state.committed[round_no] = choice
                if st.session_state.run:
                    update_run_choice(conn, st.session_state.run[0], round_no, choice)
                st.success(f"Round {round_no} committed: **{choice}**")

        # navigation
        cols = st.columns([1,1,1])
        with cols[0]:
            if st.button("⬅️ Back"):
                st.session_state.step = max(0, st.session_state.step - 1)
                if st.session_state.run: update_run_step(conn, st.session_state.run[0], st.session_state.step)
        with cols[2]:
            nxt_label = "Next ➡️"
            if st.button(nxt_label):
                st.session_state.step = min(5, st.session_state.step + 1)
                if st.session_state.run: update_run_step(conn, st.session_state.run[0], st.session_state.step)

# Step 2–4: the three rounds
if st.session_state.step == 2:
    round_section(1, R1, R1_DESC, apply_r1)

if st.session_state.step == 3:
    round_section(2, R2, R2_DESC, apply_r2, require_prior_commit=1)

if st.session_state.step == 4:
    # Note: apply_r3 handles mandatory DM +$0.10
    round_section(3, R3, R3_DESC, apply_r3, require_prior_commit=2)

# Step 5: Wrap-up – show the committed path and export
if st.session_state.step == 5:
    st.subheader("Wrap-up & Export")
    s0, s1, s2, s3 = compute_path_states()
    cmps = [
        ("Baseline", s0),
        ("After R1" if st.session_state.committed[1] else "After R1 (not committed)", s1),
        ("After R2" if st.session_state.committed[2] else "After R2 (not committed)", s2),
        ("Final (After R3)" if st.session_state.committed[3] else "Final (R3 not committed)", s3),
    ]

    rows = []
    for label, stt in cmps:
        stats = cvp(stt)
        rows.append({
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
        })
    table_df = pd.DataFrame(rows)
    st.dataframe(table_df, use_container_width=True)

    # Show chosen path
    st.markdown("**Your committed path**")
    st.write({
        "Round 1": st.session_state.committed[1],
        "Round 2": st.session_state.committed[2],
        "Round 3": st.session_state.committed[3],
        "Rules": "Compound" if st.session_state.compound else "Absolute"
    })

    # Export: Student packet (JSON) + CSV of numbers
    packet = {
        "student": {
            "name": (st.session_state.student[2] if st.session_state.student else "Solo"),
            "role": (st.session_state.student[3] if st.session_state.student else "Finance/Accounting Manager"),
            "team": (st.session_state.team[2] if st.session_state.team else None)
        },
        "rules": "Compound" if st.session_state.compound else "Absolute",
        "choices": {
            "R1": st.session_state.committed[1],
            "R2": st.session_state.committed[2],
            "R3": st.session_state.committed[3]
        },
        "timestamps": {"exported_utc": datetime.utcnow().isoformat()}
    }
    st.download_button("⬇️ Download Student Packet (JSON)",
                       data=json.dumps(packet, indent=2).encode("utf-8"),
                       file_name="student_packet.json", mime="application/json")

    st.download_button("⬇️ Download Financials (CSV)",
                       data=table_df.to_csv(index=False).encode("utf-8"),
                       file_name="financials.csv", mime="text/csv")

    # Navigation
    cols = st.columns([1,1])
    with cols[0]:
        if st.button("⬅️ Back"):
            st.session_state.step = 4
            if st.session_state.run: update_run_step(conn, st.session_state.run[0], 4)
    with cols[1]:
        if st.button("Restart (new run)"):
            # Reset for a fresh attempt but keep team/student
            st.session_state.step = 1
            st.session_state.predicted = {0: False, 1: False, 2: False, 3: False}
            st.session_state.reflected = {1: False, 2: False, 3: False}
            st.session_state.committed = {1: None, 2: None, 3: None}
            st.session_state.rationales = {1: "", 2: "", 3: ""}
            if st.session_state.mode == "Team Mode (SQLite)" and st.session_state.student:
                run = ensure_run(conn,
                                 st.session_state.team[0] if st.session_state.team else None,
                                 st.session_state.student[0],
                                 st.session_state.compound)
                st.session_state.run = run
