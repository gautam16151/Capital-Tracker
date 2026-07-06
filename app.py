"""
Capital Tracker — Flask + PostgreSQL/SQLite
Features: STCG/LTCG tax, STT, planned-profit split, payout tracking,
          configurable global settings, quarterly/yearly reports
Database priority:
  1. DATABASE_URL env var (PostgreSQL on Render/Railway/Heroku — data always persists)
  2. SQLite file (local dev, or Render with paid persistent disk via DB_DIR=/data)
"""
from flask import Flask, render_template, request, jsonify
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, date
from dateutil.relativedelta import relativedelta
import json, os, calendar

app = Flask(__name__)

# ── Database: prefer DATABASE_URL (PostgreSQL), else SQLite ──
def _database_uri():
    url = os.environ.get("DATABASE_URL", "").strip()
    if url:
        # Render/Heroku give postgres:// but SQLAlchemy needs postgresql://
        if url.startswith("postgres://"):
            url = url.replace("postgres://", "postgresql://", 1)
        return url
    base_dir = os.path.abspath(os.path.dirname(__file__))
    db_dir   = os.environ.get("DB_DIR", base_dir)
    os.makedirs(db_dir, exist_ok=True)
    return "sqlite:///" + os.path.join(db_dir, "capital_tracker.db")

app.config["SQLALCHEMY_DATABASE_URI"]        = _database_uri()
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["SQLALCHEMY_ENGINE_OPTIONS"]      = {"pool_pre_ping": True}  # survives idle disconnects
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "ct-secret-change-me")
db = SQLAlchemy(app)

# ─────────────────────────────────────────
#  HELPERS
# ─────────────────────────────────────────
def parse_date(raw):
    if not raw: return None
    try: return date.fromisoformat(raw)
    except: return None

def holding_period_days(buy_date, sell_date):
    if not buy_date or not sell_date: return None
    if isinstance(buy_date, str):  buy_date  = date.fromisoformat(buy_date)
    if isinstance(sell_date, str): sell_date = date.fromisoformat(sell_date)
    return (sell_date - buy_date).days

def compute_tax_and_split(gross_profit, buy_date, sell_date, settings,
                          planned_capital=None, actual_invested=None,
                          gain_pct=None, stt=0.0):
    """
    FINAL LOGIC (user-specified):
      planned_profit = planned_capital x gain_pct   (fixed target, on planned leg only)
      donation       = donation_pct x planned_profit
      self_payout    = self_pct     x planned_profit
      ACTUAL profit  = gross - STCG/LTCG - STT      <- all taxes considered
      reinvest       = actual_profit - donation - self_payout   <- ALL remainder to residual

    Example: planned=100, gain=10% -> planned_profit=10
             invested=150, sold=166 -> gross=16
             STCG 20% = 3.2 ; STT 0.2% of 166 = 0.332
             actual profit = 16 - 3.2 - 0.332 = 12.468
             donation(10%)=1  self(20%)=2
             reinvest = 12.468 - 1 - 2 = 9.468 -> added to next round capital
    """
    if gross_profit <= 0:
        return dict(stcg_tax=0, ltcg_tax=0, tax_total=0,
                    net_profit=gross_profit, planned_profit=0,
                    overage_profit=0,
                    donation=0, self_payout=0, reinvest=0,
                    holding_days=None, tax_type=None)

    days         = holding_period_days(buy_date, sell_date)
    stcg_rate    = float(settings.get("stcg_rate",    20))
    ltcg_rate    = float(settings.get("ltcg_rate",    12))
    donation_pct = float(settings.get("donation_pct", 50))
    self_pct     = float(settings.get("self_pct",     20))

    # Planned profit: the fixed target on planned capital
    if planned_capital and gain_pct:
        planned_target = planned_capital * float(gain_pct) / 100.0
    else:
        planned_target = gross_profit
    # Cannot distribute more than actually earned
    planned_profit = min(gross_profit, planned_target)
    overage_profit = gross_profit - planned_profit   # extra beyond planned target

    # Capital gains tax on TOTAL gross
    # If holding period unknown (no buy date), conservatively assume STCG
    is_short = (days is None) or (days <= 365)
    tax_rate = stcg_rate if is_short else ltcg_rate
    tax_type = "STCG"   if is_short else "LTCG"
    total_tax = gross_profit * tax_rate / 100.0

    # ACTUAL profit = gross minus ALL taxes (STCG/LTCG + STT)
    net_profit = gross_profit - total_tax - (stt or 0.0)

    # Donation & self payout: % of PLANNED PROFIT (not of net, not of gross)
    donation    = planned_profit * donation_pct / 100.0
    self_payout = planned_profit * self_pct     / 100.0

    # Everything remaining after ALL taxes, donation, self -> reinvest (residual)
    reinvest = net_profit - donation - self_payout
    if reinvest < 0:
        reinvest = 0.0   # safety clamp: cannot reinvest negative

    return dict(
        stcg_tax      = round(total_tax, 4) if tax_type == "STCG" else 0,
        ltcg_tax      = round(total_tax, 4) if tax_type == "LTCG" else 0,
        tax_total     = round(total_tax, 4),
        net_profit    = round(net_profit, 4),
        planned_profit= round(planned_profit, 4),
        overage_profit= round(overage_profit, 4),
        donation      = round(donation, 4),
        self_payout   = round(self_payout, 4),
        reinvest      = round(reinvest, 4),
        holding_days  = days,
        tax_type      = tax_type,
    )

# ─────────────────────────────────────────
#  MODELS
# ─────────────────────────────────────────
class GlobalSettings(db.Model):
    __tablename__ = "global_settings"
    id           = db.Column(db.Integer, primary_key=True)
    key          = db.Column(db.String(50), unique=True, nullable=False)
    value        = db.Column(db.String(200), nullable=False)
    label        = db.Column(db.String(100), default="")
    group        = db.Column(db.String(50), default="general")
    updated_at   = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self): return {"key": self.key, "value": self.value, "label": self.label, "group": self.group}


DEFAULTS = [
    ("stcg_rate",    "20",   "STCG Tax Rate (%)",           "tax"),
    ("ltcg_rate",    "12",   "LTCG Tax Rate (%)",           "tax"),
    ("stt_rate",     "0.2",  "STT on Turnover (%)",         "tax"),
    ("donation_pct", "50",   "Service Donation (%)",        "split"),
    ("self_pct",     "20",   "Self Payout (%)",             "split"),
    ("reinvest_pct", "30",   "Reinvest to Principal (%)",   "split"),
    ("currency",     "₹",    "Currency Symbol",             "general"),
]

class Plan(db.Model):
    __tablename__ = "plans"
    id            = db.Column(db.Integer, primary_key=True)
    name          = db.Column(db.String(100), default="My Plan")
    total_capital = db.Column(db.Float, nullable=False)
    currency      = db.Column(db.String(8),  default="₹")
    num_legs      = db.Column(db.Integer,    nullable=False)
    num_rounds    = db.Column(db.Integer,    nullable=False)
    gain_pct      = db.Column(db.Float,      nullable=False)
    created_at    = db.Column(db.DateTime,   default=datetime.utcnow)
    updated_at    = db.Column(db.DateTime,   default=datetime.utcnow, onupdate=datetime.utcnow)
    legs = db.relationship("Leg", back_populates="plan", cascade="all, delete-orphan", order_by="Leg.leg_number")

    def to_dict(self, include_legs=True):
        d = {
            "id": self.id, "name": self.name,
            "total_capital": self.total_capital, "currency": self.currency,
            "num_legs": self.num_legs, "num_rounds": self.num_rounds,
            "gain_pct": self.gain_pct,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
        if include_legs:
            d["legs"] = [l.to_dict(include_rounds=False) for l in self.legs]
        return d


class Leg(db.Model):
    __tablename__ = "legs"
    id               = db.Column(db.Integer, primary_key=True)
    plan_id          = db.Column(db.Integer, db.ForeignKey("plans.id"), nullable=False)
    leg_number       = db.Column(db.Integer, nullable=False)
    status           = db.Column(db.String(20), default="idle")
    initial_capital  = db.Column(db.Float, nullable=False)   # PLANNED leg size — NEVER changes
    current_capital  = db.Column(db.Float, nullable=False)   # initial + accumulated residual
    residual_balance = db.Column(db.Float, default=0.0)      # sum of all reinvested portions
    gain_pct         = db.Column(db.Float, nullable=True)
    # Cumulative totals
    total_gross_profit = db.Column(db.Float, default=0.0)
    total_stcg_tax     = db.Column(db.Float, default=0.0)
    total_ltcg_tax     = db.Column(db.Float, default=0.0)
    total_stt          = db.Column(db.Float, default=0.0)
    total_net_profit   = db.Column(db.Float, default=0.0)
    total_donation     = db.Column(db.Float, default=0.0)
    total_self_payout  = db.Column(db.Float, default=0.0)
    total_reinvested   = db.Column(db.Float, default=0.0)
    completed_rounds   = db.Column(db.Integer, default=0)
    activated_at       = db.Column(db.DateTime, nullable=True)
    updated_at         = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    plan   = db.relationship("Plan", back_populates="legs")
    rounds = db.relationship("Round", back_populates="leg", cascade="all, delete-orphan", order_by="Round.round_number")
    stocks = db.relationship("StockEntry", back_populates="leg", cascade="all, delete-orphan")

    def effective_gain_pct(self):
        return self.gain_pct if self.gain_pct is not None else self.plan.gain_pct

    def to_dict(self, include_rounds=True, include_stocks=True):
        d = {
            "id": self.id, "plan_id": self.plan_id,
            "leg_number": self.leg_number, "status": self.status,
            "initial_capital": self.initial_capital,
            "current_capital": self.current_capital,
            "residual_balance": self.residual_balance or 0,
            "gain_pct": self.gain_pct,
            "effective_gain_pct": self.effective_gain_pct(),
            "total_gross_profit": self.total_gross_profit,
            "total_stcg_tax": self.total_stcg_tax,
            "total_ltcg_tax": self.total_ltcg_tax,
            "total_stt": self.total_stt,
            "total_net_profit": self.total_net_profit,
            "total_donation": self.total_donation,
            "total_self_payout": self.total_self_payout,
            "total_reinvested": self.total_reinvested,
            "completed_rounds": self.completed_rounds,
            "activated_at": self.activated_at.isoformat() if self.activated_at else None,
            "stock_count": len(self.stocks),
        }
        if include_rounds:
            d["rounds"] = [r.to_dict() for r in self.rounds]
        if include_stocks:
            d["stocks"] = [s.to_dict() for s in self.stocks]
        return d


class Round(db.Model):
    __tablename__ = "rounds"
    id             = db.Column(db.Integer, primary_key=True)
    leg_id         = db.Column(db.Integer, db.ForeignKey("legs.id"), nullable=False)
    round_number   = db.Column(db.Integer, nullable=False)
    status         = db.Column(db.String(20), default="locked")
    start_amt      = db.Column(db.Float, nullable=True)   # actual amount deployed (planned + residual)
    end_amt        = db.Column(db.Float, nullable=True)
    planned_capital= db.Column(db.Float, nullable=True)   # leg.initial_capital at time of recording
    overage_invested=db.Column(db.Float, default=0.0)     # start_amt - planned_capital (extra deployed)
    gross_profit   = db.Column(db.Float, nullable=True)   # end_amt - start_amt (total actual profit)
    planned_profit = db.Column(db.Float, nullable=True)   # profit on planned capital portion only
    overage_profit = db.Column(db.Float, nullable=True)   # profit on overage portion → all goes to self
    stt            = db.Column(db.Float, nullable=True)
    stcg_tax       = db.Column(db.Float, nullable=True)
    ltcg_tax       = db.Column(db.Float, nullable=True)
    tax_total      = db.Column(db.Float, nullable=True)
    net_profit     = db.Column(db.Float, nullable=True)   # planned net (after tax)
    donation       = db.Column(db.Float, nullable=True)   # from planned net only
    self_payout    = db.Column(db.Float, nullable=True)   # from planned net + all overage net
    reinvested     = db.Column(db.Float, nullable=True)   # from planned net only → to residual
    tax_type       = db.Column(db.String(10), nullable=True)
    holding_days   = db.Column(db.Integer, nullable=True)
    gain_pct_used  = db.Column(db.Float, nullable=True)
    buy_date       = db.Column(db.Date, nullable=True)
    sell_date      = db.Column(db.Date, nullable=True)
    note           = db.Column(db.String(255), default="")
    recorded_at    = db.Column(db.DateTime, nullable=True)
    # Payout tracking
    donation_paid       = db.Column(db.Float, default=0.0)
    self_payout_paid    = db.Column(db.Float, default=0.0)
    donation_paid_at    = db.Column(db.DateTime, nullable=True)
    self_payout_paid_at = db.Column(db.DateTime, nullable=True)

    leg = db.relationship("Leg", back_populates="rounds")

    def to_dict(self):
        return {
            "id": self.id, "leg_id": self.leg_id,
            "round_number": self.round_number, "status": self.status,
            "start_amt": self.start_amt, "end_amt": self.end_amt,
            "planned_capital": self.planned_capital,
            "overage_invested": self.overage_invested or 0,
            "gross_profit": self.gross_profit,
            "planned_profit": self.planned_profit,
            "overage_profit": self.overage_profit or 0,
            "stt": self.stt, "stcg_tax": self.stcg_tax, "ltcg_tax": self.ltcg_tax,
            "tax_total": self.tax_total, "net_profit": self.net_profit,
            "donation": self.donation, "self_payout": self.self_payout,
            "reinvested": self.reinvested,
            "tax_type": self.tax_type, "holding_days": self.holding_days,
            "gain_pct_used": self.gain_pct_used,
            "buy_date": self.buy_date.isoformat() if self.buy_date else None,
            "sell_date": self.sell_date.isoformat() if self.sell_date else None,
            "note": self.note,
            "recorded_at": self.recorded_at.isoformat() if self.recorded_at else None,
            "donation_paid": self.donation_paid or 0,
            "self_payout_paid": self.self_payout_paid or 0,
            "donation_due": round((self.donation or 0) - (self.donation_paid or 0), 4),
            "self_payout_due": round((self.self_payout or 0) - (self.self_payout_paid or 0), 4),
            "donation_paid_at": self.donation_paid_at.isoformat() if self.donation_paid_at else None,
            "self_payout_paid_at": self.self_payout_paid_at.isoformat() if self.self_payout_paid_at else None,
        }


class StockEntry(db.Model):
    __tablename__ = "stock_entries"
    id          = db.Column(db.Integer, primary_key=True)
    leg_id      = db.Column(db.Integer, db.ForeignKey("legs.id"), nullable=False)
    round_id    = db.Column(db.Integer, db.ForeignKey("rounds.id"), nullable=True)
    stock_name  = db.Column(db.String(50), nullable=False)
    cmp         = db.Column(db.Float, nullable=True)    # current market price at buy time
    buy_price   = db.Column(db.Float, nullable=False)   # = cmp when auto-computed
    qty         = db.Column(db.Float, nullable=False)   # auto = investment / cmp
    investment  = db.Column(db.Float, nullable=True)    # planned investment amount
    buy_date    = db.Column(db.Date, nullable=True)
    notes       = db.Column(db.String(255), default="")
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at  = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    leg   = db.relationship("Leg", back_populates="stocks")
    round = db.relationship("Round")

    @property
    def total_value(self): return self.qty * self.buy_price

    def to_dict(self):
        return {
            "id": self.id, "leg_id": self.leg_id, "round_id": self.round_id,
            "stock_name": self.stock_name, "cmp": self.cmp,
            "qty": self.qty, "buy_price": self.buy_price,
            "investment": self.investment, "total_value": self.total_value,
            "buy_date": self.buy_date.isoformat() if self.buy_date else None,
            "notes": self.notes,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class PayoutTransaction(db.Model):
    """Records a bank transfer for donation or self-payout."""
    __tablename__ = "payout_transactions"
    id           = db.Column(db.Integer, primary_key=True)
    plan_id      = db.Column(db.Integer, db.ForeignKey("plans.id"), nullable=False)
    payout_type  = db.Column(db.String(20), nullable=False)   # donation | self
    amount       = db.Column(db.Float, nullable=False)
    reference    = db.Column(db.String(100), default="")      # UTR / bank ref
    note         = db.Column(db.String(255), default="")
    paid_at      = db.Column(db.Date, nullable=False)
    created_at   = db.Column(db.DateTime, default=datetime.utcnow)

    plan = db.relationship("Plan")

    def to_dict(self):
        return {
            "id": self.id, "plan_id": self.plan_id,
            "payout_type": self.payout_type, "amount": self.amount,
            "reference": self.reference, "note": self.note,
            "paid_at": self.paid_at.isoformat() if self.paid_at else None,
            "created_at": self.created_at.isoformat(),
        }


# ─────────────────────────────────────────
#  INIT DB & DEFAULTS
# ─────────────────────────────────────────
def seed_settings():
    for key, val, label, grp in DEFAULTS:
        if not GlobalSettings.query.filter_by(key=key).first():
            db.session.add(GlobalSettings(key=key, value=val, label=label, group=grp))
    db.session.commit()

def get_settings():
    rows = GlobalSettings.query.all()
    return {r.key: r.value for r in rows}

with app.app_context():
    db.create_all()
    seed_settings()

# ─────────────────────────────────────────
#  FRONTEND
# ─────────────────────────────────────────
@app.route("/")
def index(): return render_template("index.html")

# ─────────────────────────────────────────
#  SETTINGS ROUTES
# ─────────────────────────────────────────
@app.route("/api/settings", methods=["GET"])
def list_settings():
    return jsonify([s.to_dict() for s in GlobalSettings.query.all()])

@app.route("/api/settings", methods=["PATCH"])
def update_settings():
    data = request.json  # {key: value, ...}
    for key, val in data.items():
        s = GlobalSettings.query.filter_by(key=key).first()
        if s:
            s.value = str(val)
            s.updated_at = datetime.utcnow()
        else:
            db.session.add(GlobalSettings(key=key, value=str(val)))
    db.session.commit()
    return jsonify(get_settings())

# ─────────────────────────────────────────
#  PLAN ROUTES
# ─────────────────────────────────────────
@app.route("/api/plans", methods=["GET"])
def list_plans():
    return jsonify([p.to_dict() for p in Plan.query.order_by(Plan.created_at.desc()).all()])

@app.route("/api/plans", methods=["POST"])
def create_plan():
    data    = request.json
    leg_amt = data["total_capital"] / data["num_legs"]
    plan = Plan(
        name=data.get("name","My Plan"), total_capital=data["total_capital"],
        currency=data.get("currency","₹"), num_legs=data["num_legs"],
        num_rounds=data["num_rounds"], gain_pct=data["gain_pct"],
    )
    db.session.add(plan); db.session.flush()
    for i in range(data["num_legs"]):
        leg = Leg(plan_id=plan.id, leg_number=i+1,
                  initial_capital=leg_amt, current_capital=leg_amt)
        db.session.add(leg); db.session.flush()
        for r in range(data["num_rounds"]):
            db.session.add(Round(leg_id=leg.id, round_number=r+1, status="locked"))
    db.session.commit()
    return jsonify(plan.to_dict()), 201

@app.route("/api/plans/<int:pid>", methods=["GET"])
def get_plan(pid):
    return jsonify(Plan.query.get_or_404(pid).to_dict())

@app.route("/api/plans/<int:pid>", methods=["PATCH"])
def update_plan(pid):
    plan = Plan.query.get_or_404(pid); data = request.json
    for f in ["name","currency","gain_pct"]:
        if f in data: setattr(plan, f, data[f])
    plan.updated_at = datetime.utcnow(); db.session.commit()
    return jsonify(plan.to_dict())

@app.route("/api/plans/<int:pid>", methods=["DELETE"])
def delete_plan(pid):
    plan = Plan.query.get_or_404(pid); db.session.delete(plan); db.session.commit()
    return jsonify({"deleted": pid})

@app.route("/api/plans/<int:pid>/export", methods=["GET"])
def export_plan(pid):
    plan = Plan.query.get_or_404(pid)
    out  = plan.to_dict(include_legs=False)
    out["legs"] = [l.to_dict(include_rounds=True, include_stocks=True) for l in plan.legs]
    out["settings"] = get_settings()
    return jsonify(out)

# ─────────────────────────────────────────
#  LEG ROUTES
# ─────────────────────────────────────────
@app.route("/api/legs/<int:lid>", methods=["GET"])
def get_leg(lid): return jsonify(Leg.query.get_or_404(lid).to_dict())

@app.route("/api/legs/<int:lid>/activate", methods=["POST"])
def activate_leg(lid):
    leg = Leg.query.get_or_404(lid)
    if leg.status != "idle": return jsonify({"error":"Leg is not idle"}), 400
    leg.status = "active"; leg.activated_at = datetime.utcnow()
    r1 = Round.query.filter_by(leg_id=leg.id, round_number=1).first()
    if r1: r1.status = "pending"; r1.start_amt = leg.current_capital
    db.session.flush()
    data = request.json or {}
    sname = (data.get("stock_name") or "").strip().upper()
    if sname:
        cmp_  = float(data.get("cmp", 0) or data.get("buy_price", 0))
        inv   = float(data.get("investment", 0))
        qty   = round(inv / cmp_, 4) if cmp_ > 0 and inv > 0 else float(data.get("qty", 0))
        price = cmp_ if cmp_ > 0 else float(data.get("buy_price", 0))
        if qty > 0 and price > 0:
            bd = parse_date(data.get("buy_date"))
            se = StockEntry(leg_id=leg.id, round_id=r1.id if r1 else None,
                            stock_name=sname, cmp=cmp_, buy_price=price,
                            qty=qty, investment=inv or qty*price,
                            buy_date=bd, notes=data.get("notes",""))
            db.session.add(se)
            if r1:
                r1.buy_date = bd
                # Deployed = what was ACTUALLY invested (can exceed planned+residual)
                if inv and inv > 0:
                    r1.start_amt = inv
    db.session.commit()
    return jsonify(leg.to_dict())

@app.route("/api/legs/<int:lid>/pause", methods=["POST"])
def toggle_pause(lid):
    leg = Leg.query.get_or_404(lid)
    if leg.status == "active": leg.status = "paused"
    elif leg.status == "paused": leg.status = "active"
    else: return jsonify({"error":"Not active/paused"}), 400
    db.session.commit(); return jsonify(leg.to_dict())

@app.route("/api/legs/<int:lid>/gain", methods=["PATCH"])
def set_leg_gain(lid):
    leg = Leg.query.get_or_404(lid); data = request.json
    g = data.get("gain_pct")
    if not g or float(g) <= 0: return jsonify({"error":"Invalid gain_pct"}), 400
    leg.gain_pct = float(g); db.session.commit(); return jsonify(leg.to_dict())

# ─────────────────────────────────────────
#  ROUND ROUTES
# ─────────────────────────────────────────
def _apply_round(rnd, end_amt, sell_date, note, settings, revert=False):
    """
    FINAL LOGIC (user-specified):
      planned_profit = leg.initial_capital x gain_pct (fixed target)
      donation       = donation_pct x planned_profit
      self_payout    = self_pct x planned_profit
      tax            = STCG/LTCG on total gross; STT on sell value
      reinvest       = (gross - tax) - donation - self  -> ALL remainder to residual
      next round deploys: planned_capital + residual_balance
    """
    leg = rnd.leg

    if revert:
        leg.total_gross_profit -= rnd.gross_profit  or 0
        leg.total_stcg_tax     -= rnd.stcg_tax      or 0
        leg.total_ltcg_tax     -= rnd.ltcg_tax      or 0
        leg.total_stt          -= rnd.stt            or 0
        leg.total_net_profit   -= rnd.net_profit     or 0
        leg.total_donation     -= rnd.donation       or 0
        leg.total_self_payout  -= rnd.self_payout    or 0
        leg.total_reinvested   -= rnd.reinvested     or 0
        leg.residual_balance   -= rnd.reinvested     or 0
        if leg.residual_balance < 0:
            leg.residual_balance = 0
        leg.completed_rounds   -= 1

    planned_capital  = leg.initial_capital           # frozen leg size
    actual_invested  = rnd.start_amt or planned_capital  # what was actually deployed
    overage          = max(0, actual_invested - planned_capital)  # extra beyond planned

    gross   = end_amt - actual_invested              # total profit on what was deployed
    stt_v   = end_amt * float(settings.get("stt_rate", 0.2)) / 100
    buy_dt  = rnd.buy_date

    tx = compute_tax_and_split(
        gross, buy_dt, sell_date, settings,
        planned_capital=planned_capital,
        actual_invested=actual_invested,
        gain_pct=leg.effective_gain_pct(),
        stt=stt_v,
    )

    rnd.end_amt         = end_amt
    rnd.planned_capital = planned_capital
    rnd.overage_invested= overage
    rnd.gross_profit    = round(gross, 4)
    rnd.planned_profit  = tx["planned_profit"]
    rnd.overage_profit  = tx["overage_profit"]
    rnd.stt             = round(stt_v, 4)
    rnd.stcg_tax        = tx["stcg_tax"]
    rnd.ltcg_tax        = tx["ltcg_tax"]
    rnd.tax_total       = tx["tax_total"]
    rnd.net_profit      = tx["net_profit"]
    rnd.donation        = tx["donation"]
    rnd.self_payout     = tx["self_payout"]
    rnd.reinvested      = tx["reinvest"]
    rnd.tax_type        = tx["tax_type"]
    rnd.holding_days    = tx["holding_days"]
    rnd.gain_pct_used   = leg.effective_gain_pct()
    rnd.sell_date       = sell_date
    rnd.note            = note
    rnd.status          = "done"
    rnd.recorded_at     = datetime.utcnow()

    # ── Update leg aggregates ──
    leg.total_gross_profit += gross
    leg.total_stcg_tax     += tx["stcg_tax"]
    leg.total_ltcg_tax     += tx["ltcg_tax"]
    leg.total_stt          += stt_v
    leg.total_net_profit   += tx["net_profit"]
    leg.total_donation     += tx["donation"]
    leg.total_self_payout  += tx["self_payout"]
    leg.total_reinvested   += tx["reinvest"]
    leg.completed_rounds   += 1

    # ── Residual grows only from reinvested portion on profit; loss = no change ──
    if gross > 0:
        leg.residual_balance = (leg.residual_balance or 0) + tx["reinvest"]

    # Deploy for next round = planned + accumulated residual
    leg.current_capital = planned_capital + (leg.residual_balance or 0)
    return leg.current_capital


@app.route("/api/rounds/<int:rid>/record", methods=["POST"])
def record_round(rid):
    rnd = Round.query.get_or_404(rid)
    if rnd.status != "pending": return jsonify({"error":"Round not pending"}), 400
    data     = request.json
    end_amt  = float(data.get("end_amt", 0))
    if end_amt <= 0: return jsonify({"error":"end_amt must be > 0"}), 400
    # User can override deployed amount (what they ACTUALLY invested this round)
    actual_inv = data.get("actual_invested")
    if actual_inv is not None and float(actual_inv) > 0:
        rnd.start_amt = float(actual_inv)
    sell_date = parse_date(data.get("sell_date")) or date.today()
    note     = data.get("note","")
    settings = get_settings()

    new_cap = _apply_round(rnd, end_amt, sell_date, note, settings)
    leg = rnd.leg

    nxt = Round.query.filter_by(leg_id=leg.id, round_number=rnd.round_number+1).first()
    if nxt:
        nxt.status = "pending"; nxt.start_amt = new_cap
    else:
        leg.status = "completed"
    leg.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"round": rnd.to_dict(), "leg": leg.to_dict(include_rounds=False, include_stocks=False)})


@app.route("/api/rounds/<int:rid>", methods=["PATCH"])
def edit_round(rid):
    rnd = Round.query.get_or_404(rid)
    if rnd.status != "done": return jsonify({"error":"Round not done"}), 400
    data     = request.json
    end_amt  = float(data.get("end_amt", rnd.end_amt))
    actual_inv = data.get("actual_invested")
    if actual_inv is not None and float(actual_inv) > 0:
        rnd.start_amt = float(actual_inv)
    sell_date = parse_date(data.get("sell_date")) or rnd.sell_date
    note     = data.get("note", rnd.note)
    settings = get_settings()

    new_cap = _apply_round(rnd, end_amt, sell_date, note, settings, revert=True)
    leg = rnd.leg

    nxt = Round.query.filter_by(leg_id=leg.id, round_number=rnd.round_number+1).first()
    if nxt and nxt.start_amt is not None:
        nxt.start_amt = new_cap
    leg.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"round": rnd.to_dict(), "leg": leg.to_dict(include_rounds=False, include_stocks=False)})


# ─────────────────────────────────────────
#  STOCK ENTRY ROUTES
# ─────────────────────────────────────────
@app.route("/api/legs/<int:lid>/stocks", methods=["GET"])
def list_stocks(lid):
    return jsonify([s.to_dict() for s in Leg.query.get_or_404(lid).stocks])

@app.route("/api/legs/<int:lid>/stocks", methods=["POST"])
def add_stock(lid):
    leg  = Leg.query.get_or_404(lid); data = request.json
    sn   = (data.get("stock_name") or "").strip().upper()
    if not sn: return jsonify({"error":"stock_name required"}), 400
    cmp_ = float(data.get("cmp", 0) or data.get("buy_price", 0))
    inv  = float(data.get("investment", 0))
    qty  = round(inv / cmp_, 4) if cmp_ > 0 and inv > 0 else float(data.get("qty", 0))
    price = cmp_ if cmp_ > 0 else float(data.get("buy_price", 0))
    if qty <= 0 or price <= 0: return jsonify({"error":"qty/price invalid"}), 400
    bd = parse_date(data.get("buy_date"))
    se = StockEntry(leg_id=lid, round_id=data.get("round_id"),
                    stock_name=sn, cmp=cmp_, buy_price=price,
                    qty=qty, investment=inv or qty*price,
                    buy_date=bd, notes=data.get("notes",""))
    db.session.add(se); db.session.commit()
    return jsonify(se.to_dict()), 201

@app.route("/api/stocks/<int:sid>", methods=["PATCH"])
def update_stock(sid):
    se = StockEntry.query.get_or_404(sid); data = request.json
    if "stock_name" in data: se.stock_name = data["stock_name"].strip().upper()
    if "cmp"        in data:
        se.cmp = float(data["cmp"])
        inv = float(data.get("investment", se.investment or 0))
        if se.cmp > 0 and inv > 0:
            se.qty = round(inv / se.cmp, 4)
            se.buy_price = se.cmp
            se.investment = inv
    if "buy_price"  in data: se.buy_price = float(data["buy_price"])
    if "qty"        in data: se.qty = float(data["qty"])
    if "investment" in data: se.investment = float(data["investment"])
    if "notes"      in data: se.notes = data["notes"]
    if "buy_date"   in data: se.buy_date = parse_date(data["buy_date"])
    se.updated_at = datetime.utcnow(); db.session.commit()
    return jsonify(se.to_dict())

@app.route("/api/stocks/<int:sid>", methods=["DELETE"])
def delete_stock(sid):
    se = StockEntry.query.get_or_404(sid); db.session.delete(se); db.session.commit()
    return jsonify({"deleted": sid})

# ─────────────────────────────────────────
#  PAYOUT ROUTES
# ─────────────────────────────────────────
@app.route("/api/plans/<int:pid>/payouts", methods=["GET"])
def list_payouts(pid):
    txns = PayoutTransaction.query.filter_by(plan_id=pid).order_by(PayoutTransaction.paid_at.desc()).all()
    return jsonify([t.to_dict() for t in txns])

@app.route("/api/plans/<int:pid>/payouts", methods=["POST"])
def add_payout(pid):
    """Record a bank transfer. Updates matching round payout_paid fields."""
    Plan.query.get_or_404(pid)
    data = request.json
    ptype  = data.get("payout_type","self")   # donation | self
    amount = float(data.get("amount", 0))
    if amount <= 0: return jsonify({"error":"amount must be > 0"}), 400
    paid_at = parse_date(data.get("paid_at")) or date.today()

    txn = PayoutTransaction(
        plan_id=pid, payout_type=ptype, amount=amount,
        reference=data.get("reference",""), note=data.get("note",""),
        paid_at=paid_at,
    )
    db.session.add(txn)

    # Auto-allocate to unpaid rounds (oldest first)
    remaining = amount
    rounds_due = (
        Round.query
        .join(Leg, Round.leg_id == Leg.id)
        .filter(Leg.plan_id == pid, Round.status == "done")
        .order_by(Round.recorded_at)
        .all()
    )
    for rnd in rounds_due:
        if remaining <= 0: break
        if ptype == "donation":
            due = (rnd.donation or 0) - (rnd.donation_paid or 0)
            if due > 0:
                pay = min(due, remaining)
                rnd.donation_paid = (rnd.donation_paid or 0) + pay
                rnd.donation_paid_at = datetime.utcnow()
                remaining -= pay
        else:
            due = (rnd.self_payout or 0) - (rnd.self_payout_paid or 0)
            if due > 0:
                pay = min(due, remaining)
                rnd.self_payout_paid = (rnd.self_payout_paid or 0) + pay
                rnd.self_payout_paid_at = datetime.utcnow()
                remaining -= pay

    db.session.commit()
    return jsonify(txn.to_dict()), 201

@app.route("/api/payouts/<int:tid>", methods=["PATCH"])
def update_payout(tid):
    txn = PayoutTransaction.query.get_or_404(tid); data = request.json
    for f in ["amount","reference","note","payout_type"]:
        if f in data: setattr(txn, f, data[f])
    if "paid_at" in data: txn.paid_at = parse_date(data["paid_at"])
    db.session.commit(); return jsonify(txn.to_dict())

@app.route("/api/payouts/<int:tid>", methods=["DELETE"])
def delete_payout(tid):
    txn = PayoutTransaction.query.get_or_404(tid); db.session.delete(txn); db.session.commit()
    return jsonify({"deleted": tid})

# ─────────────────────────────────────────
#  PORTFOLIO SUMMARY
# ─────────────────────────────────────────
@app.route("/api/plans/<int:pid>/portfolio", methods=["GET"])
def portfolio(pid):
    plan = Plan.query.get_or_404(pid)
    all_stocks = StockEntry.query.join(Leg).filter(Leg.plan_id==pid).all()
    by_stock = {}
    for s in all_stocks:
        n = s.stock_name
        if n not in by_stock:
            by_stock[n] = {"stock_name":n,"total_qty":0,"total_value":0,"entries":0,"legs":set()}
        by_stock[n]["total_qty"]   += s.qty
        by_stock[n]["total_value"] += s.total_value
        by_stock[n]["entries"]     += 1
        by_stock[n]["legs"].add(s.leg.leg_number)
    consolidated = []
    for k,v in sorted(by_stock.items(), key=lambda x:-x[1]["total_value"]):
        v["legs"] = sorted(v["legs"]); consolidated.append(v)

    legs = plan.legs
    return jsonify({
        "plan_id": pid,
        "total_capital":        plan.total_capital,
        "portfolio_value":      sum(l.current_capital for l in legs),
        "total_gross_profit":   sum(l.total_gross_profit for l in legs),
        "total_stcg_tax":       sum(l.total_stcg_tax    for l in legs),
        "total_ltcg_tax":       sum(l.total_ltcg_tax    for l in legs),
        "total_stt":            sum(l.total_stt         for l in legs),
        "total_net_profit":     sum(l.total_net_profit  for l in legs),
        "total_donation":       sum(l.total_donation    for l in legs),
        "total_self_payout":    sum(l.total_self_payout for l in legs),
        "total_reinvested":     sum(l.total_reinvested  for l in legs),
        "total_invested_stocks":sum(s.total_value for s in all_stocks),
        "stock_count":          len(all_stocks),
        "unique_stocks":        len(by_stock),
        "consolidated":         consolidated,
        "all_entries":          [s.to_dict() for s in all_stocks],
    })

# ─────────────────────────────────────────
#  REPORTS
# ─────────────────────────────────────────
def _rounds_for_plan(pid):
    return (
        Round.query.join(Leg).filter(Leg.plan_id==pid, Round.status=="done")
        .order_by(Round.sell_date, Round.recorded_at).all()
    )

@app.route("/api/plans/<int:pid>/reports/yearly", methods=["GET"])
def report_yearly(pid):
    Plan.query.get_or_404(pid)
    rounds = _rounds_for_plan(pid)
    years = {}
    for rnd in rounds:
        yr = (rnd.sell_date or rnd.recorded_at.date()).year if rnd.sell_date or rnd.recorded_at else "unknown"
        if yr not in years: years[yr] = _empty_report_row()
        _add_round_to_row(years[yr], rnd)
    result = []
    for yr in sorted(years.keys()):
        row = years[yr]; row["period"] = str(yr)
        _finalise_row(row); result.append(row)
    return jsonify(result)

@app.route("/api/plans/<int:pid>/reports/quarterly", methods=["GET"])
def report_quarterly(pid):
    Plan.query.get_or_404(pid)
    rounds = _rounds_for_plan(pid)
    quarters = {}
    for rnd in rounds:
        dt = rnd.sell_date or (rnd.recorded_at.date() if rnd.recorded_at else None)
        if not dt: continue
        q = f"{dt.year}-Q{(dt.month-1)//3+1}"
        if q not in quarters: quarters[q] = _empty_report_row()
        _add_round_to_row(quarters[q], rnd)
    result = []
    for q in sorted(quarters.keys()):
        row = quarters[q]; row["period"] = q
        _finalise_row(row); result.append(row)
    return jsonify(result)

@app.route("/api/plans/<int:pid>/reports/tax", methods=["GET"])
def report_tax(pid):
    """Tax statement: STCG and LTCG breakdown per round."""
    Plan.query.get_or_404(pid)
    rounds = _rounds_for_plan(pid)
    rows = []
    for rnd in rounds:
        leg = rnd.leg
        rows.append({
            "leg": leg.leg_number,
            "round": rnd.round_number,
            "sell_date": rnd.sell_date.isoformat() if rnd.sell_date else None,
            "buy_date":  rnd.buy_date.isoformat() if rnd.buy_date else None,
            "holding_days": rnd.holding_days,
            "tax_type": rnd.tax_type,
            "gross_profit": rnd.gross_profit,
            "stt": rnd.stt,
            "stcg_tax": rnd.stcg_tax,
            "ltcg_tax": rnd.ltcg_tax,
            "tax_total": rnd.tax_total,
            "net_profit": rnd.net_profit,
        })
    total_stcg = sum(r.stcg_tax or 0 for r in rounds)
    total_ltcg = sum(r.ltcg_tax or 0 for r in rounds)
    total_stt  = sum(r.stt or 0 for r in rounds)
    return jsonify({
        "rows": rows,
        "total_stcg_tax": total_stcg,
        "total_ltcg_tax": total_ltcg,
        "total_stt": total_stt,
        "total_tax": total_stcg + total_ltcg + total_stt,
    })

@app.route("/api/plans/<int:pid>/reports/payout", methods=["GET"])
def report_payout(pid):
    """Payout report: what's due vs paid for donation and self."""
    Plan.query.get_or_404(pid)
    rounds = _rounds_for_plan(pid)
    total_donation  = sum(r.donation or 0 for r in rounds)
    total_self      = sum(r.self_payout or 0 for r in rounds)
    paid_donation   = sum(r.donation_paid or 0 for r in rounds)
    paid_self       = sum(r.self_payout_paid or 0 for r in rounds)
    txns = PayoutTransaction.query.filter_by(plan_id=pid).order_by(PayoutTransaction.paid_at).all()
    return jsonify({
        "total_donation_due":  round(total_donation, 4),
        "total_donation_paid": round(paid_donation, 4),
        "donation_pending":    round(total_donation - paid_donation, 4),
        "total_self_due":      round(total_self, 4),
        "total_self_paid":     round(paid_self, 4),
        "self_pending":        round(total_self - paid_self, 4),
        "transactions":        [t.to_dict() for t in txns],
    })

@app.route("/api/plans/<int:pid>/cagr", methods=["GET"])
def cagr_dashboard(pid):
    """
    CAGR & compounding analysis:
      - realized CAGR (annualized) on total value created
      - capital growth timeline (historical, per completed round)
      - projection for remaining rounds using avg realized reinvest rate
      - with-reinvest vs without-reinvest comparison (the compounding effect)
      - per-leg growth table
    """
    plan   = Plan.query.get_or_404(pid)
    rounds = _rounds_for_plan(pid)   # done rounds, ordered by sell_date

    invested      = plan.total_capital
    current_value = sum(l.current_capital for l in plan.legs)
    extracted     = sum((l.total_donation or 0) + (l.total_self_payout or 0) for l in plan.legs)
    taxes_paid    = sum((l.total_stcg_tax or 0) + (l.total_ltcg_tax or 0) + (l.total_stt or 0) for l in plan.legs)
    total_value   = current_value + extracted   # capital + everything paid out

    # ── Elapsed time: first activation (or first sell) to last sell (or today) ──
    start_dt = None
    for l in plan.legs:
        if l.activated_at:
            d = l.activated_at.date()
            if start_dt is None or d < start_dt: start_dt = d
    if start_dt is None and rounds:
        start_dt = rounds[0].sell_date
    end_dt = rounds[-1].sell_date if rounds else date.today()
    if end_dt is None: end_dt = date.today()
    elapsed_days = max(1, (end_dt - start_dt).days) if start_dt else 0

    # ── Realized CAGR (annualized) ──
    realized_cagr = None
    simple_growth = None
    if invested > 0:
        simple_growth = (total_value - invested) / invested * 100
        if elapsed_days >= 30:   # need at least a month for meaningful annualization
            realized_cagr = ((total_value / invested) ** (365.0 / elapsed_days) - 1) * 100

    # ── Average per-round rates (realized) ──
    done_n = len(rounds)
    total_deployed_sum = sum(r.start_amt or 0 for r in rounds)
    avg_gross_rate     = (sum(r.gross_profit or 0 for r in rounds) / total_deployed_sum * 100) if total_deployed_sum else 0
    avg_reinvest_rate  = (sum(r.reinvested  or 0 for r in rounds) / total_deployed_sum * 100) if total_deployed_sum else 0

    # ── Historical timeline: cumulative capital after each completed round ──
    timeline = []
    cum_reinvest = 0.0
    cum_extract  = 0.0
    for i, r in enumerate(rounds, start=1):
        cum_reinvest += (r.reinvested or 0)
        cum_extract  += (r.donation or 0) + (r.self_payout or 0)
        timeline.append({
            "n": i,
            "date": r.sell_date.isoformat() if r.sell_date else None,
            "capital": round(invested + cum_reinvest, 2),
            "total_value": round(invested + cum_reinvest + cum_extract, 2),
        })

    # ── Projection for remaining rounds (compounding effect) ──
    total_rounds     = plan.num_legs * plan.num_rounds
    remaining        = max(0, total_rounds - done_n)
    ri_rate          = avg_reinvest_rate / 100.0 if avg_reinvest_rate > 0 else 0.0
    # Per-step rate scaled: each "round" here is one leg-round; capital grows by
    # reinvest on the deployed slice. Aggregate approximation: capital *= (1 + ri_rate/num_legs)
    step_rate        = ri_rate / max(1, plan.num_legs)
    projection = []
    proj_cap = invested + cum_reinvest
    proj_cap_flat = invested + cum_reinvest   # if you STOPPED reinvesting now
    for step in range(1, remaining + 1):
        proj_cap = proj_cap * (1 + step_rate)
        projection.append({
            "n": done_n + step,
            "capital": round(proj_cap, 2),
            "capital_no_reinvest": round(proj_cap_flat, 2),
        })

    final_with    = projection[-1]["capital"] if projection else (invested + cum_reinvest)
    final_without = proj_cap_flat
    compounding_gain = round(final_with - final_without, 2)

    # ── Per-leg growth ──
    leg_growth = []
    for l in plan.legs:
        growth_pct = ((l.current_capital - l.initial_capital) / l.initial_capital * 100) if l.initial_capital else 0
        leg_growth.append({
            "leg": l.leg_number,
            "status": l.status,
            "initial": round(l.initial_capital, 2),
            "current": round(l.current_capital, 2),
            "residual": round(l.residual_balance or 0, 2),
            "growth_pct": round(growth_pct, 2),
            "rounds_done": l.completed_rounds,
        })
    leg_growth.sort(key=lambda x: -x["growth_pct"])

    return jsonify({
        "invested":        round(invested, 2),
        "current_value":   round(current_value, 2),
        "extracted":       round(extracted, 2),
        "taxes_paid":      round(taxes_paid, 2),
        "total_value":     round(total_value, 2),
        "simple_growth_pct": round(simple_growth, 2) if simple_growth is not None else None,
        "realized_cagr":   round(realized_cagr, 2) if realized_cagr is not None else None,
        "elapsed_days":    elapsed_days,
        "start_date":      start_dt.isoformat() if start_dt else None,
        "rounds_done":     done_n,
        "rounds_total":    total_rounds,
        "avg_gross_rate":  round(avg_gross_rate, 3),
        "avg_reinvest_rate": round(avg_reinvest_rate, 3),
        "timeline":        timeline,
        "projection":      projection[:120],   # cap payload
        "final_with_reinvest":    round(final_with, 2),
        "final_without_reinvest": round(final_without, 2),
        "compounding_gain":       compounding_gain,
    })


@app.route("/api/plans/<int:pid>/earnings", methods=["GET"])
def earnings_dashboard(pid):
    """
    Full earnings dashboard:
    - Total gross, taxes, net profit
    - Donation: earned vs transferred to bank vs pending
    - Self payout: earned vs transferred to bank vs pending
    - Reinvested principal additions
    - Month-by-month breakdown
    - Recent transactions
    - Per-leg summary
    """
    plan = Plan.query.get_or_404(pid)
    rounds = _rounds_for_plan(pid)
    txns   = PayoutTransaction.query.filter_by(plan_id=pid).order_by(PayoutTransaction.paid_at.desc()).all()

    # ── Totals ──
    total_gross     = sum(r.gross_profit  or 0 for r in rounds)
    total_stt       = sum(r.stt           or 0 for r in rounds)
    total_stcg      = sum(r.stcg_tax      or 0 for r in rounds)
    total_ltcg      = sum(r.ltcg_tax      or 0 for r in rounds)
    total_tax       = sum(r.tax_total     or 0 for r in rounds) + total_stt
    total_net       = sum(r.net_profit    or 0 for r in rounds)
    total_donation  = sum(r.donation      or 0 for r in rounds)
    total_self      = sum(r.self_payout   or 0 for r in rounds)
    total_reinvest  = sum(r.reinvested    or 0 for r in rounds)

    # ── Bank transfers ──
    don_txns  = [t for t in txns if t.payout_type == "donation"]
    self_txns = [t for t in txns if t.payout_type == "self"]
    don_transferred  = sum(t.amount for t in don_txns)
    self_transferred = sum(t.amount for t in self_txns)
    don_pending      = round(total_donation - don_transferred, 4)
    self_pending     = round(total_self - self_transferred, 4)

    # ── Monthly breakdown ──
    monthly = {}
    for r in rounds:
        dt = r.sell_date or (r.recorded_at.date() if r.recorded_at else None)
        if not dt: continue
        key = f"{dt.year}-{dt.month:02d}"
        if key not in monthly:
            monthly[key] = dict(
                month=key, label=dt.strftime("%b %Y"),
                rounds=0, gross=0, tax=0, stt=0, net=0,
                donation=0, self_payout=0, reinvested=0
            )
        m = monthly[key]
        m["rounds"]     += 1
        m["gross"]      += r.gross_profit or 0
        m["stt"]        += r.stt or 0
        m["tax"]        += (r.tax_total or 0) + (r.stt or 0)
        m["net"]        += r.net_profit or 0
        m["donation"]   += r.donation or 0
        m["self_payout"] += r.self_payout or 0
        m["reinvested"] += r.reinvested or 0

    # Add bank transfer amounts per month
    txn_by_month = {}
    for t in txns:
        if not t.paid_at: continue
        key = f"{t.paid_at.year}-{t.paid_at.month:02d}"
        if key not in txn_by_month:
            txn_by_month[key] = {"donation_transferred": 0, "self_transferred": 0}
        if t.payout_type == "donation":
            txn_by_month[key]["donation_transferred"] += t.amount
        else:
            txn_by_month[key]["self_transferred"] += t.amount

    monthly_list = []
    for key in sorted(monthly.keys()):
        row = monthly[key]
        txm = txn_by_month.get(key, {})
        row["donation_transferred"] = txm.get("donation_transferred", 0)
        row["self_transferred"]     = txm.get("self_transferred", 0)
        for k in row:
            if isinstance(row[k], float): row[k] = round(row[k], 2)
        monthly_list.append(row)

    # ── Per-leg summary ──
    leg_summary = []
    for leg in plan.legs:
        done_rounds = [r for r in leg.rounds if r.status == "done"]
        leg_summary.append({
            "leg_number":   leg.leg_number,
            "status":       leg.status,
            "rounds_done":  len(done_rounds),
            "gross":        round(leg.total_gross_profit, 2),
            "tax":          round(leg.total_stcg_tax + leg.total_ltcg_tax + leg.total_stt, 2),
            "net":          round(leg.total_net_profit, 2),
            "donation":     round(leg.total_donation, 2),
            "self_payout":  round(leg.total_self_payout, 2),
            "reinvested":   round(leg.total_reinvested, 2),
        })

    # ── Recent 10 rounds ──
    recent_rounds = []
    for r in sorted(rounds, key=lambda x: x.recorded_at or datetime.min, reverse=True)[:10]:
        recent_rounds.append({
            "leg":        r.leg.leg_number,
            "round":      r.round_number,
            "sell_date":  r.sell_date.isoformat() if r.sell_date else None,
            "gross":      round(r.gross_profit or 0, 2),
            "tax_total":  round((r.tax_total or 0) + (r.stt or 0), 2),
            "net":        round(r.net_profit or 0, 2),
            "donation":   round(r.donation or 0, 2),
            "self_payout":round(r.self_payout or 0, 2),
            "reinvested": round(r.reinvested or 0, 2),
            "tax_type":   r.tax_type,
        })

    return jsonify({
        # Hero numbers
        "total_gross":          round(total_gross, 2),
        "total_stt":            round(total_stt, 2),
        "total_stcg":           round(total_stcg, 2),
        "total_ltcg":           round(total_ltcg, 2),
        "total_tax":            round(total_tax, 2),
        "total_net":            round(total_net, 2),
        # Donation
        "total_donation":       round(total_donation, 2),
        "donation_transferred": round(don_transferred, 2),
        "donation_pending":     round(don_pending, 2),
        # Self payout
        "total_self":           round(total_self, 2),
        "self_transferred":     round(self_transferred, 2),
        "self_pending":         round(self_pending, 2),
        # Reinvested
        "total_reinvest":       round(total_reinvest, 2),
        # Counts
        "completed_rounds":     len(rounds),
        "active_legs":          sum(1 for l in plan.legs if l.status == "active"),
        "completed_legs":       sum(1 for l in plan.legs if l.status == "completed"),
        # Breakdown
        "monthly":              monthly_list,
        "leg_summary":          leg_summary,
        "recent_rounds":        recent_rounds,
        "recent_transactions":  [t.to_dict() for t in txns[:10]],
    })


def _empty_report_row():
    return dict(rounds=0, turnover=0, gross_profit=0, stt=0,
                stcg_tax=0, ltcg_tax=0, tax_total=0, net_profit=0,
                donation=0, self_payout=0, reinvested=0,
                stcg_rounds=0, ltcg_rounds=0)

def _add_round_to_row(row, rnd):
    row["rounds"]       += 1
    row["turnover"]     += rnd.end_amt or 0
    row["gross_profit"] += rnd.gross_profit or 0
    row["stt"]          += rnd.stt or 0
    row["stcg_tax"]     += rnd.stcg_tax or 0
    row["ltcg_tax"]     += rnd.ltcg_tax or 0
    row["tax_total"]    += rnd.tax_total or 0
    row["net_profit"]   += rnd.net_profit or 0
    row["donation"]     += rnd.donation or 0
    row["self_payout"]  += rnd.self_payout or 0
    row["reinvested"]   += rnd.reinvested or 0
    if rnd.tax_type == "STCG": row["stcg_rounds"] += 1
    else: row["ltcg_rounds"] += 1

def _finalise_row(row):
    for k in row:
        if isinstance(row[k], float): row[k] = round(row[k], 2)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
