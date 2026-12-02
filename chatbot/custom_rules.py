"""
chatbot/custom_rules.py -- business questions that need real logic, not just
filter/sum.  Each rule is (regex, handler).  handler(low, user, match) returns
a result dict, or None to let the generic engine handle the question.
Add one function per report: low stock, pending POs, FG stock, ...
"""
import re

from django.apps import apps
from django.db.models import Q, Sum

MAX_ROWS = 20
_SKIP = (r"\b(where|between|lot|transaction|opening|fg|group|by|per|order|sort|"
         r"count|how many|average|highest|lowest|history|movement|search|find)\b|[<>=]")


def rm_stock(low, user, m):
    """'show todays stock', 'current stock', 'stock of RM-101'  -> Store.RMStock balances."""
    from .engine import can_view, scope_queryset
    if re.search(_SKIP, low):
        return None
    model = apps.get_model("Store", "RMStock")
    if not can_view(user, model):
        return {"ok": False, "type": "text", "message": "You don't have permission to view stock."}
    qs = scope_queryset(user, model, model._default_manager.all())
    item = re.search(r"\b(?:of|for)\s+([\w\-./]+)", low)
    if item:
        qs = qs.filter(item_code__icontains=item.group(1))
    rows = list(qs.values("item_code").annotate(total_qty=Sum("qty"))
                .filter(total_qty__gt=0).order_by("item_code")[:MAX_ROWS])
    grand = qs.aggregate(t=Sum("qty"))["t"]
    return {"ok": True, "type": "table",
            "message": f"Current RM stock (as of now): total qty {grand or 0}. For FG/WIP stock, ask separately.",
            "columns": ["item_code", "total_qty"], "rows": rows, "total": len(rows)}


def not_ready_stock(low, user, m):
    """Stop the generic engine from answering FG/WIP/... questions with RM data."""
    if re.search(r"\bopening stock\b", low) and re.search(r"\b(rm|fg)\b", low):
        return None
    return {"ok": False, "type": "text", "message": (
        "I can answer RM stock now. For FG / WIP / consumable / subcontract stock I need "
        "the calculation rule first. For opening stock, say 'opening stock rm' or 'opening stock fg'.")}


def low_stock(low, user, m):
    """'low stock', 'items below minimum level' -> RM balance vs Planning min level."""
    from .engine import can_view, scope_queryset
    rm = apps.get_model("Store", "RMStock")
    mm = apps.get_model("Planning", "UpdateItemWiseMinMax")
    if not (can_view(user, rm) and can_view(user, mm)):
        return {"ok": False, "type": "text", "message": "You don't have permission to view this."}
    bal = {r["item_code"]: r["t"] or 0 for r in
           scope_queryset(user, rm, rm._default_manager.all())
           .values("item_code").annotate(t=Sum("qty"))}
    rows = []
    for r in mm._default_manager.filter(min_level__gt=0).values(
            "item_code", "description", "min_level", "re_order_level"):
        have = bal.get(r["item_code"], 0)
        if have < r["min_level"]:
            rows.append({"item_code": r["item_code"], "description": r["description"],
                         "stock": have, "min_level": r["min_level"],
                         "short_by": r["min_level"] - have})
    rows.sort(key=lambda x: x["short_by"], reverse=True)
    return {"ok": True, "type": "table",
            "message": f"{len(rows)} items are below minimum level (RM stock vs Min/Max planning)",
            "columns": ["item_code", "description", "stock", "min_level", "short_by"],
            "rows": rows[:MAX_ROWS], "total": len(rows)}


IRN_COLS = ["invoice_no", "invoice_Date", "bill_to", "buyer_legal_name", "irn", "irn_status",
            "ack_no", "ack_date", "irn_error", "irn_cancel_reason", "irn_cancel_date"]


def irn_report(low, user, m):
    """IRN (e-invoice) questions on Sales.Invoice: generated / pending / cancelled / error."""
    from .engine import can_view, scope_queryset, _date_range, _py_filter, _dt, _is_text
    if re.search(r"\b(where|between)\b|[<>=]", low):
        return None  # let the generic engine handle explicit conditions
    inv = apps.get_model("Sales", "Invoice")
    if not can_view(user, inv):
        return {"ok": False, "type": "text", "message": "You don't have permission to view invoices."}
    qs = scope_queryset(user, inv, inv._default_manager.all())

    def empty(f):
        return Q(**{f"{f}__isnull": True}) | Q(**{f: ""})
    cancelled = Q(irn_status__icontains="cancel") | ~empty("irn_cancel_date")

    dr = _date_range(low)
    if dr:
        df = inv._meta.get_field("invoice_Date")
        if _is_text(df):
            qs = _py_filter(qs, df, lambda v: (d := _dt(v)) is not None and dr[0] <= d <= dr[1])
        else:
            look = "__date__range" if df.get_internal_type() == "DateTimeField" else "__range"
            qs = qs.filter(**{df.name + look: dr})

    if re.search(r"cancel", low):
        title, qs = "IRN cancelled", qs.filter(cancelled)
    elif re.search(r"\b(pending|not|nahi|nhi|without|missing|bina)\b", low):
        title, qs = "IRN pending (not generated)", qs.filter(empty("irn")).exclude(cancelled)
    elif re.search(r"error|fail", low):
        title, qs = "IRN error", qs.filter(~empty("irn_error"))
    elif re.search(r"generat|done|success|complete", low):
        title, qs = "IRN generated", qs.exclude(empty("irn")).exclude(cancelled)
    else:  # summary of all
        gen = qs.exclude(empty("irn")).exclude(cancelled).count()
        pend = qs.filter(empty("irn")).exclude(cancelled).count()
        canc = qs.filter(cancelled).count()
        rows = [{"status": "IRN generated", "count": gen},
                {"status": "IRN pending (not generated)", "count": pend},
                {"status": "IRN cancelled", "count": canc},
                {"status": "Total invoices", "count": qs.count()}]
        return {"ok": True, "type": "table", "message": "Invoice IRN summary",
                "columns": ["status", "count"], "rows": rows, "total": 4}

    cols = [c for c in IRN_COLS if c in {f.name for f in inv._meta.concrete_fields}]
    total = qs.count()
    rows = list(qs.order_by("-pk").values(*cols)[:MAX_ROWS])
    shown = f" (showing {len(rows)})" if total > len(rows) else ""
    return {"ok": True, "type": "table", "message": f"{total} invoices: {title}{shown}",
            "columns": cols, "rows": rows, "total": total}


RULES = [
    (r"\birn\b", irn_report),
    (r"\b(low stock|below (?:the )?(?:min|minimum|reorder|re-order)|shortage|reorder)\b", low_stock),
    (r"\b(?:fg|finished goods?|wip|consumable|subcon(?:tract)?)\s+stock\b|\bopening stock\b", not_ready_stock),
    (r"\bstock\b", rm_stock),
     
]


# =====================================================================
#  PLANNING / SALES / PURCHASE reports  (questions from the "Planning"
#  and "Purchase" sheet).  These run BEFORE the generic engine, on the
#  raw question, so spelling mistakes (sheadule, shedual, remainng,
#  planing) are fixed here first.
# =====================================================================
import logging
from datetime import date as _date
from decimal import Decimal

_log = logging.getLogger("chatbot")

_TYPOS = [
    (r"\b(?:sheadule|shedule|shedual|sheduale|schedual|scedule|shedul|sheadual)s?\b", "schedule"),
    (r"\bplaning\b", "planning"),
    (r"\b(?:remainng|remaning|remainig|remaing|reaming)\b", "remaining"),
    (r"\bquantity\b", "qty"),
    (r"\btoday'?s\b", "today"),
]
_NUMWORDS = {"one": 1, "two": 2, "three": 3, "five": 5, "ten": 10, "twenty": 20}


def fix_typos(q):
    low = " " + str(q).lower().strip() + " "
    for pat, rep in _TYPOS:
        low = re.sub(pat, rep, low)
    return re.sub(r"\s+", " ", low).strip().rstrip("?!. ")


def _top_n(low, default=10):
    m = re.search(r"\b(?:top|first|highest|high)\s+(\d+|" + "|".join(_NUMWORDS) + r")\b", low)
    if not m:
        return default
    v = m.group(1)
    return min(int(v) if v.isdigit() else _NUMWORDS[v], MAX_ROWS)


def _n(v):
    from .engine import _num
    return _num(v) or Decimal(0)


def _d(v):
    from .engine import _dt
    return _dt(v)


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _ym(v):
    """(year, month) from a date OR text like 2026-12 / 12-2026 / December 2026 / Dec-26."""
    if v is None or v == "":
        return None
    d = _d(v)
    if d:
        return d.year, d.month
    s = str(v).strip().lower()
    m = re.search(r"\b(20\d\d)\s*[-/_ .]\s*(\d{1,2})\b", s)
    if m and 1 <= int(m.group(2)) <= 12:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"\b(\d{1,2})\s*[-/_ .]\s*(20\d\d)\b", s)
    if m and 1 <= int(m.group(1)) <= 12:
        return int(m.group(2)), int(m.group(1))
    m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[\s,\-_/.']*(\d{2,4})\b", s)
    if m:
        y = int(m.group(2))
        return (y + 2000 if y < 100 else y), _MONTHS[m.group(1)]
    m = re.search(r"\b(\d{4})(\d{2})\b", s)
    if m and 1 <= int(m.group(2)) <= 12:
        return int(m.group(1)), int(m.group(2))
    return None


def _today():
    from django.utils import timezone
    return timezone.localdate()


def _period(low):
    """(start, end, label) for 'this month' / 'today' / 'last month' ... or None = all time."""
    from .engine import _date_range
    dr = _date_range(low)
    if not dr:
        return None
    return dr[0], dr[1], low


def _denied(what):
    return {"ok": False, "type": "text", "message": f"You don't have permission to view {what}."}


def _table(msg, cols, rows, total=None):
    return {"ok": True, "type": "table", "message": msg, "columns": cols,
            "rows": rows, "total": total if total is not None else len(rows)}


def _model(app, name):
    try:
        return apps.get_model(app, name)
    except LookupError:
        return None


def _latest_rates():
    """item_code -> latest sale rate (from Sales invoice item lines)."""
    it = _model("Sales", "NewgstsalesItemDetails")
    rates = {}
    if it:
        for code, rate in it._default_manager.order_by("-pk").values_list("item_code", "rate")[:50000]:
            if code and code not in rates:
                r = _n(rate)
                if r:
                    rates[code] = r
    return rates


def _month_schedule_rows(low, user):
    """ProductionSchedule rows of the asked month, summed per item."""
    from .engine import can_view, scope_queryset
    ps = _model("Planning", "ProductionSchedule")
    if not ps or not can_view(user, ps):
        return None
    today = _today()
    want = (today.year, today.month)
    if re.search(r"\blast month\b", low):
        e = today.replace(day=1) - __import__("datetime").timedelta(days=1)
        want = (e.year, e.month)
    agg = {}
    qs = scope_queryset(user, ps, ps._default_manager.all())
    for r in qs.values("schedule_month", "item_code", "item_description", "customer_name",
                       "sch_qty", "due_dispatch_date", "sch_rec_on"):
        ym = _ym(r["schedule_month"]) or _ym(r["due_dispatch_date"]) or _ym(r["sch_rec_on"])
        if ym != want:
            continue
        key = (r["item_code"], r["customer_name"])
        a = agg.setdefault(key, {"item_code": r["item_code"], "description": r["item_description"],
                                 "customer": r["customer_name"], "sch_qty": Decimal(0)})
        a["sch_qty"] += _n(r["sch_qty"])
    return list(agg.values()), want


def schedule_report(low, user):
    """'show this month schedule' / '... schedule qty' / '... schedule value'."""
    got = _month_schedule_rows(low, user)
    if got is None:
        return _denied("the production schedule")
    rows, (y, m) = got
    label = f"{_date(y, m, 1):%B %Y}"
    if not rows:
        return {"ok": True, "type": "text", "message": f"No schedule found for {label}."}
    rates = _latest_rates()
    for r in rows:
        r["rate"] = rates.get(r["item_code"], Decimal(0))
        r["value"] = round(r["sch_qty"] * r["rate"], 2)
    tq, tv = sum(r["sch_qty"] for r in rows), sum(r["value"] for r in rows)
    no_rate = sum(1 for r in rows if not r["rate"])
    note = f" ({no_rate} items have no sale rate yet)" if no_rate else ""
    if re.search(r"\bvalue\b|\bamount\b|\bworth\b", low):
        rows.sort(key=lambda r: r["value"], reverse=True)
        cols, msg = ["item_code", "customer", "sch_qty", "rate", "value"], \
            f"Schedule value {label}: Rs {tv:,.2f} for {len(rows)} items{note}"
    elif re.search(r"\bqty\b", low):
        rows.sort(key=lambda r: r["sch_qty"], reverse=True)
        cols, msg = ["item_code", "customer", "sch_qty"], \
            f"Schedule qty {label}: {tq:,.2f} for {len(rows)} items"
    else:
        rows.sort(key=lambda r: r["sch_qty"], reverse=True)
        cols, msg = ["item_code", "description", "customer", "sch_qty", "rate", "value"], \
            f"Schedule {label}: {len(rows)} items, total qty {tq:,.2f}, value Rs {tv:,.2f}{note}"
    return _table(msg, cols, [{c: (float(v) if isinstance(v, Decimal) else v)
                               for c, v in r.items() if c in cols} for r in rows[:MAX_ROWS]], len(rows))


def remaining_schedule(low, user):
    """remaining = this month's schedule qty - this month's invoiced qty (minus returns)."""
    from .engine import can_view
    got = _month_schedule_rows(low, user)
    if got is None:
        return _denied("the production schedule")
    rows, (y, m) = got
    inv = _model("Sales", "NewgstsalesItemDetails")
    if not inv or not can_view(user, inv):
        return _denied("invoices")
    sent = {}
    for code, d, q, rq in inv._default_manager.values_list("item_code", "inv_date", "inv_qty", "return_qty"):
        dd = _d(d)
        if dd and (dd.year, dd.month) == (y, m):
            sent[code] = sent.get(code, Decimal(0)) + _n(q) - _n(rq)
    out = []
    for r in rows:
        done = sent.get(r["item_code"], Decimal(0))
        rem = r["sch_qty"] - done
        if rem > 0:
            out.append({"item_code": r["item_code"], "customer": r["customer"],
                        "sch_qty": float(r["sch_qty"]), "dispatched": float(done), "remaining": float(rem)})
    out.sort(key=lambda r: r["remaining"], reverse=True)
    total = sum(r["remaining"] for r in out)
    return _table(f"Remaining schedule {_date(y, m, 1):%B %Y}: {len(out)} items, "
                  f"{total:,.2f} qty still to dispatch (schedule qty minus invoiced qty this month)",
                  ["item_code", "customer", "sch_qty", "dispatched", "remaining"], out[:MAX_ROWS], len(out))


def todays_plan(low, user):
    from .engine import can_view, scope_queryset
    dp = _model("Planning", "DispatchPlan")
    if not dp or not can_view(user, dp):
        return _denied("the dispatch plan")
    today = _today()
    rows = []
    for r in scope_queryset(user, dp, dp._default_manager.all()).order_by("-pk").values(
            "plan_date", "customer_name", "item", "plan_quantity", "machine", "po_no", "remark")[:20000]:
        if _d(r["plan_date"]) == today:
            rows.append(r)
    if not rows:
        return {"ok": True, "type": "text", "message": f"No dispatch plan found for today ({today:%d-%m-%Y})."}
    return _table(f"Today's plan ({today:%d-%m-%Y}): {len(rows)} lines",
                  ["plan_date", "customer_name", "item", "plan_quantity", "machine", "po_no", "remark"],
                  rows[:MAX_ROWS], len(rows))


def high_material_sales(low, user):
    from .engine import can_view
    inv = _model("Sales", "NewgstsalesItemDetails")
    if not inv or not can_view(user, inv):
        return _denied("sales")
    per = _period(low)
    n = _top_n(low)
    agg = {}
    for code, d, q, rq, amt in inv._default_manager.values_list(
            "item_code", "inv_date", "inv_qty", "return_qty", "total_amt"):
        if per:
            dd = _d(d)
            if not dd or not (per[0] <= dd <= per[1]):
                continue
        a = agg.setdefault(code, {"item_code": code, "qty": Decimal(0), "amount": Decimal(0)})
        a["qty"] += _n(q) - _n(rq)
        a["amount"] += _n(amt)
    rows = sorted(agg.values(), key=lambda r: r["amount"], reverse=True)[:n]
    when = "this month" if per and "month" in low else ("today" if per and "today" in low else "all time")
    return _table(f"Top {len(rows)} materials by sales value ({when})", ["item_code", "qty", "amount"],
                  [{"item_code": r["item_code"], "qty": float(r["qty"]), "amount": float(round(r["amount"], 2))}
                   for r in rows])


# Purchase order item tables: (model name, item field, description field, qty field, rate field)
PO_ITEM_MODELS = [
    ("ItemDetail", "Item", "ItemDescription", "Qty", "Rate"),
    ("MYDetail", "Item", "ItemDescription", "Qty", "Rate"),
]


def _po_dates_for(model):
    """item-row pk -> PO date, found through a FK or a many-to-many link to PurchasePO.
    Returns None when no link to PurchasePO exists (then dates cannot be used)."""
    po = _model("Purchase", "PurchasePO")
    if not po:
        return None
    po_date = {pk: _d(v) for pk, v in po._default_manager.values_list("pk", "PoDate")}
    for f in model._meta.concrete_fields:                      # item row has FK to PO
        if f.is_relation and f.related_model is po:
            return {pk: po_date.get(po_pk)
                    for pk, po_pk in model._default_manager.values_list("pk", f.name + "_id")}
    for f in po._meta.many_to_many:                            # PO has M2M to item rows
        if f.related_model is model:
            through = f.remote_field.through
            src, tgt = f.m2m_field_name(), f.m2m_reverse_field_name()
            return {item_pk: po_date.get(po_pk) for po_pk, item_pk in
                    through._default_manager.values_list(src + "_id", tgt + "_id")}
    return None


def top_purchase_items(low, user):
    from .engine import can_view
    per = _period(low)
    n = _top_n(low)
    agg, used, note = {}, 0, ""
    for name, f_item, f_desc, f_qty, f_rate in PO_ITEM_MODELS:
        m = _model("Purchase", name)
        if not m or not can_view(user, m):
            continue
        used += 1
        dates = _po_dates_for(m) if per else None
        if per and dates is None:
            note = " (date filter not possible: item table is not linked to PO date, showing all)"
        for pk, item, desc, q, r in m._default_manager.values_list("pk", f_item, f_desc, f_qty, f_rate):
            if per and dates is not None:
                dd = dates.get(pk)
                if not dd or not (per[0] <= dd <= per[1]):
                    continue
            a = agg.setdefault(item, {"item": item, "description": desc,
                                      "qty": Decimal(0), "amount": Decimal(0)})
            a["qty"] += _n(q)
            a["amount"] += _n(q) * _n(r)
    if not used:
        return _denied("purchase items")
    rows = sorted(agg.values(), key=lambda r: r["amount"], reverse=True)[:n]
    when = "this month" if per and dates is not None else "all months"
    return _table(f"Top {len(rows)} purchased items by value (qty x rate, {when}){note}",
                  ["item", "description", "qty", "amount"],
                  [{"item": r["item"], "description": r["description"], "qty": float(r["qty"]),
                    "amount": float(round(r["amount"], 2))} for r in rows])


RAW_RULES = [
    (r"\bremaining\b.*\bschedule\b|\bschedule\b.*\bremaining\b", remaining_schedule),
    (r"\btoday\b.*\bplan\b|\bplan\b.*\btoday\b|\bdispatch plan\b", todays_plan),
    (r"\bschedule\b", schedule_report),
    (r"\b(?:high|highest|top|best)\b.*\bpurchase\b|\bpurchase\b.*\b(?:high|highest|top)\b", top_purchase_items),
    (r"\b(?:high|highest|top|best)\b.*\bsales?\b|\bsales?\b.*\b(?:high|highest|top)\b", high_material_sales),
]


def answer_raw(question, user):
    """Called by engine.answer() first. Returns a result dict, or None = not my question."""
    low = fix_typos(question)
    for pattern, handler in RAW_RULES:
        if re.search(pattern, low):
            try:
                return handler(low, user)
            except ValueError:
                raise
            except Exception:
                _log.exception("custom rule failed: %r", question)
                return None
    return None


MAX_QUESTIONS = 10


def split_questions(text):
    """One message with many questions -> list of single questions.
    Splits on new lines, ';' and '?'. Numbering (1. / 2) / -) and one-word
    headings like 'Planning' or 'Purchase' are dropped."""
    parts = re.split(r"[\r\n;?]+", str(text))
    out = []
    for p in parts:
        p = re.sub(r"^\s*(?:\d+\s*[.)\-:]|[-*\u2022])\s*", "", p).strip()
        if p:
            out.append(p)
    if len(out) > 1:                       # headings only matter when there are several lines
        out = [q for q in out if len(q.split()) >= 2]
    return out[:MAX_QUESTIONS]
