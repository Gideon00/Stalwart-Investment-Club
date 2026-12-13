import csv
import io
<<<<<<< HEAD
from datetime import datetime, date
from flask import Blueprint, render_template, request, Response, flash
=======
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from flask import Blueprint, Response, flash, render_template, request

>>>>>>> master
from helpers import get_db, login_required

reports_bp = Blueprint('reports', __name__)

<<<<<<< HEAD

def get_month_range(month_str):
    """Convert 'YYYY-MM' string to first and last day of that month."""
    dt = datetime.strptime(month_str, '%Y-%m')
    # First day
    first_day = dt.date().replace(day=1)
    # Last day — go to next month then subtract one day
    if first_day.month == 12:
        last_day = first_day.replace(year=first_day.year + 1, month=1, day=1)
    else:
        last_day = first_day.replace(month=first_day.month + 1, day=1)
    return first_day, last_day

=======
ZERO = Decimal('0')
KOBO = Decimal('0.01')
DEFAULT_AFTER_DAYS = 33          # same rule as resolve_loan_status in loans.py


# ═════════════════════════════════════════════════════════════════════════════
# Small helpers
# ═════════════════════════════════════════════════════════════════════════════

def dec(value):
    """Always work in Decimal so report totals match the ledger to the kobo."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value or 0))


def add_months(first_of_month, n):
    idx = first_of_month.year * 12 + (first_of_month.month - 1) + n
    return date(idx // 12, idx % 12 + 1, 1)


def month_window(raw):
    """
    'YYYY-MM' -> (first day, first day of next month, was_valid).
    The end is exclusive, so queries use  >= start AND < end.
    """
    try:
        start = datetime.strptime(raw, '%Y-%m').date().replace(day=1)
        return start, add_months(start, 1), True
    except (ValueError, TypeError):
        start = date.today().replace(day=1)
        return start, add_months(start, 1), False


def pct_change(current, previous):
    current, previous = dec(current), dec(previous)
    if previous == 0:
        return None
    return float((current - previous) / previous * 100)


def live_status_sql(alias='l'):
    """
    Loan status worked out from the numbers, not from loans.status, so the
    report is right even if nobody has opened /loans lately.
    Mirrors resolve_loan_status() in loans.py. The date is generated here on
    the server (never user input), so inlining it is safe.
    """
    today = f"DATE '{date.today().isoformat()}'"
    return f"""(CASE
        WHEN {alias}.total_repayable - {alias}.amount_paid <= 0 THEN 'completed'
        WHEN {today} > {alias}.due_date + {DEFAULT_AFTER_DAYS} THEN 'defaulted'
        WHEN {today} > {alias}.due_date THEN 'overdue'
        ELSE 'active'
    END)"""


def today_sql():
    return f"DATE '{date.today().isoformat()}'"


# ═════════════════════════════════════════════════════════════════════════════
# Template filters
# ═════════════════════════════════════════════════════════════════════════════

@reports_bp.app_template_filter('naira')
def naira(value):
    value = dec(value)
    sign = '-' if value < 0 else ''
    return f"{sign}₦{abs(value):,.2f}"


@reports_bp.app_template_filter('dmy')
def dmy(value, with_time=False):
    if not value:
        return '—'
    if isinstance(value, (date, datetime)):
        return value.strftime('%d-%m-%Y %H:%M' if with_time and isinstance(value, datetime) else '%d-%m-%Y')
    return str(value)


# ═════════════════════════════════════════════════════════════════════════════
# SQL building blocks
# ═════════════════════════════════════════════════════════════════════════════

# For every repayment in the ledger, work out how much of it was interest.
#
#   cycle_no     which repayment cycle the payment belongs to
#                (0 = original loan, 1 = after the first rollover, ...)
#   interest_due the interest that cycle had to pay off
#   paid_before  what was already paid in that cycle before this payment
#
# Payments are applied to interest first, same rule as your original
# LEAST(amount_paid, interest_due) queries.
PAYMENT_INTEREST_CTES = """
payments AS (
    SELECT
        t.id,
        t.reference_id AS loan_id,
        t.amount,
        t.created_at,
        (SELECT COUNT(*) FROM roll_over r
          WHERE r.loan_id = t.reference_id
            AND r.created_at <= t.created_at) AS cycle_no,
        (SELECT COUNT(*) FROM roll_over r
          WHERE r.loan_id = t.reference_id) AS total_rolls
    FROM transactions t
    WHERE t.transaction_type = 'repayment'
      AND t.reference_table = 'loans'
),
payment_interest AS (
    SELECT
        x.id AS txn_id,
        x.loan_id,
        x.amount,
        x.created_at,
        LEAST(x.amount, GREATEST(x.interest_due - x.paid_before, 0)) AS interest_part
    FROM (
        SELECT
            p.id,
            p.loan_id,
            p.amount,
            p.created_at,
            CASE
                -- the live cycle: loans.interest_amount is current
                WHEN p.cycle_no = p.total_rolls THEN l.interest_amount
                -- the original cycle, before the first rollover
                WHEN p.cycle_no = 0 THEN
                    (r1.amount_paid + r1.amount_rolled)
                    - ROUND((r1.amount_paid + r1.amount_rolled)
                            / (1 + r1.interest_rate / 100), 2)
                -- a middle cycle: the interest set by the rollover that started it
                ELSE rk.new_interest
            END AS interest_due,
            COALESCE(SUM(p.amount) OVER (
                PARTITION BY p.loan_id, p.cycle_no
                ORDER BY p.created_at, p.id
                ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING
            ), 0) AS paid_before
        FROM payments p
        JOIN loans l ON l.id = p.loan_id
        LEFT JOIN roll_over r1 ON r1.loan_id = p.loan_id AND r1.roll_num = 1
        LEFT JOIN roll_over rk ON rk.loan_id = p.loan_id AND rk.roll_num = p.cycle_no
    ) x
)
"""

# All-time interest, using your closed-cycle + current-cycle logic.
SHAREABLE_INCOME_SQL = """
WITH cycles AS (
    SELECT
        r.amount_paid,
        CASE
            WHEN r.roll_num = 1 THEN
                (r.amount_paid + r.amount_rolled)
                - ROUND((r.amount_paid + r.amount_rolled)
                        / (1 + r.interest_rate / 100), 2)
            ELSE LAG(r.new_interest) OVER (
                PARTITION BY r.loan_id ORDER BY r.roll_num
            )
        END AS interest_due
    FROM roll_over r
)
SELECT
    (SELECT COALESCE(SUM(
        CASE WHEN amount_paid > 0 THEN LEAST(amount_paid, interest_due) ELSE 0 END
    ), 0) FROM cycles) AS rollover_interest,

    (SELECT COALESCE(SUM(
        LEAST(GREATEST(COALESCE(amount_paid, 0), 0),
              GREATEST(COALESCE(interest_amount, 0), 0))
    ), 0) FROM loans) AS current_interest,

    (SELECT COALESCE(SUM(amount_paid - total_repayable), 0)
       FROM loans WHERE amount_paid > total_repayable) AS overpayments
"""


# ═════════════════════════════════════════════════════════════════════════════
# Data fetchers (each returns plain dicts / Decimals, nothing template-specific)
# ═════════════════════════════════════════════════════════════════════════════

def period_summary(db, start, end):
    """Everything that happened in [start, end)."""
    contrib = db.execute("""
        SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS count
        FROM contributions
        WHERE contribution_date >= %s AND contribution_date < %s
    """, start, end)[0]

    tx = db.execute("""
        SELECT
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'repayment'), 0) AS repayments,
            COUNT(*)             FILTER (WHERE transaction_type = 'repayment')     AS repayment_count,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'loan_disbursement'), 0) AS disbursed,
            COUNT(*)             FILTER (WHERE transaction_type = 'loan_disbursement')     AS disbursed_count,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'expense'), 0)   AS expenses,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'borrowing'), 0) AS borrowings,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'borrowing_repayment'), 0) AS borrowing_repayments,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'withdrawal'), 0) AS withdrawals
        FROM transactions
        WHERE created_at >= %s AND created_at < %s
    """, start, end)[0]

    interest = db.execute(
        "WITH " + PAYMENT_INTEREST_CTES + """
        SELECT COALESCE(SUM(interest_part), 0) AS total
        FROM payment_interest
        WHERE created_at >= %s AND created_at < %s
    """, start, end)[0]['total']

    fees = db.execute("""
        SELECT
            COALESCE(SUM(amount), 0) AS collected,
            COALESCE(SUM(amount) FILTER (WHERE is_refunded), 0) AS refunded
        FROM fees
        WHERE created_at >= %s AND created_at < %s
    """, start, end)[0]

    s = {
        'contributions': dec(contrib['total']),
        'contribution_count': contrib['count'],
        'repayments': dec(tx['repayments']),
        'repayment_count': tx['repayment_count'],
        'disbursed': dec(tx['disbursed']),
        'disbursed_count': tx['disbursed_count'],
        'expenses': dec(tx['expenses']),
        'borrowings': dec(tx['borrowings']),
        'borrowing_repayments': dec(tx['borrowing_repayments']),
        'withdrawals': dec(tx['withdrawals']),
        'interest': dec(interest),
        'fees_collected': dec(fees['collected']),
        'fees_refunded': dec(fees['refunded']),
    }
    s['net_fees'] = s['fees_collected'] - s['fees_refunded']
    s['principal_repaid'] = s['repayments'] - s['interest']
    s['net_movement'] = (
        s['contributions'] + s['repayments'] + s['borrowings']
        - s['disbursed'] - s['borrowing_repayments']
        - s['expenses'] - s['withdrawals'] - s['net_fees']
    )
    return s


def build_deltas(current, previous):
    keys = ['contributions', 'disbursed', 'repayments', 'interest']
    return {k: pct_change(current[k], previous[k]) for k in keys}


def monthly_trend(db, end_month):
    """Twelve months ending at end_month, for the cash-flow chart."""
    start = add_months(end_month, -11)
    end = add_months(end_month, 1)

    contrib = {r['ym']: dec(r['total']) for r in db.execute("""
        SELECT to_char(contribution_date, 'YYYY-MM') AS ym, SUM(amount) AS total
        FROM contributions
        WHERE contribution_date >= %s AND contribution_date < %s
        GROUP BY 1
    """, start, end)}

    tx = {r['ym']: r for r in db.execute("""
        SELECT
            to_char(created_at, 'YYYY-MM') AS ym,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'repayment'), 0) AS repayments,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'loan_disbursement'), 0) AS disbursed
        FROM transactions
        WHERE created_at >= %s AND created_at < %s
        GROUP BY 1
    """, start, end)}

    interest = {r['ym']: dec(r['total']) for r in db.execute(
        "WITH " + PAYMENT_INTEREST_CTES + """
        SELECT to_char(created_at, 'YYYY-MM') AS ym, SUM(interest_part) AS total
        FROM payment_interest
        WHERE created_at >= %s AND created_at < %s
        GROUP BY 1
    """, start, end)}

    points = []
    for i in range(12):
        m = add_months(start, i)
        key = m.strftime('%Y-%m')
        row = tx.get(key)
        money_in = contrib.get(key, ZERO) + (dec(row['repayments']) if row else ZERO)
        money_out = dec(row['disbursed']) if row else ZERO
        points.append({
            'key': key,
            'label': m.strftime('%b'),
            'year': m.strftime('%Y') if (i == 0 or m.month == 1) else '',
            'full_label': m.strftime('%B %Y'),
            'money_in': money_in,
            'money_out': money_out,
            'interest': interest.get(key, ZERO),
            'selected': m == end_month,
        })

    peak = max([p['money_in'] for p in points] + [p['money_out'] for p in points] + [Decimal('1')])
    for p in points:
        for src, dst in (('money_in', 'in_pct'), ('money_out', 'out_pct')):
            pct = float(p[src] / peak * 100)
            p[dst] = round(max(pct, 2.0), 1) if p[src] > 0 else 0
    return points


def portfolio_snapshot(db):
    """Where the loan book stands today, using live statuses."""
    status = live_status_sql('l')
    rows = db.execute(f"""
        SELECT {status} AS status,
               COUNT(*) AS loans,
               COALESCE(SUM(GREATEST(l.total_repayable - l.amount_paid, 0)), 0) AS outstanding
        FROM loans l
        GROUP BY 1
    """)
    by_status = {r['status']: r for r in rows}

    outstanding_total = sum((dec(by_status[s]['outstanding']) for s in ('active', 'overdue', 'defaulted')
                             if s in by_status), ZERO)

    meta = [
        ('active', 'On schedule', 'bg-primary'),
        ('overdue', 'Overdue', 'bg-error'),
        ('defaulted', 'Defaulted', 'bg-outline'),
    ]
    segments = []
    for key, label, css in meta:
        row = by_status.get(key)
        amount = dec(row['outstanding']) if row else ZERO
        segments.append({
            'key': key,
            'label': label,
            'css': css,
            'count': row['loans'] if row else 0,
            'amount': amount,
            'pct': float(amount / outstanding_total * 100) if outstanding_total > 0 else 0,
        })

    at_risk = sum((s['amount'] for s in segments if s['key'] != 'active'), ZERO)

    due_soon = db.execute(f"""
        SELECT COUNT(*) AS loans,
               COALESCE(SUM(GREATEST(l.total_repayable - l.amount_paid, 0)), 0) AS balance
        FROM loans l
        WHERE {status} = 'active'
          AND l.due_date <= {today_sql()} + 7
    """)[0]

    attention = db.execute(f"""
        SELECT * FROM (
            SELECT
                l.id AS loan_id,
                b.full_name AS borrower_name,
                b.phone,
                l.due_date,
                GREATEST(l.total_repayable - l.amount_paid, 0) AS balance,
                {status} AS status,
                ({today_sql()} - l.due_date) AS days_overdue,
                (SELECT COUNT(*) FROM roll_over r WHERE r.loan_id = l.id) AS rollovers
            FROM loans l
            JOIN borrowers b ON b.id = l.borrower_id
        ) x
        WHERE status IN ('overdue', 'defaulted')
        ORDER BY days_overdue DESC
        LIMIT 10
    """)

    return {
        'segments': segments,
        'outstanding': outstanding_total,
        'at_risk': at_risk,
        'at_risk_pct': float(at_risk / outstanding_total * 100) if outstanding_total > 0 else 0,
        'completed_count': by_status['completed']['loans'] if 'completed' in by_status else 0,
        'due_soon_count': due_soon['loans'],
        'due_soon_amount': dec(due_soon['balance']),
        'attention': attention,
    }


def fund_position(db, outstanding):
    """Cash at hand and shareable income, all-time."""
    contributions_total = dec(db.execute(
        "SELECT COALESCE(SUM(amount), 0) AS total FROM contributions"
    )[0]['total'])

    tx = db.execute("""
        SELECT
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'repayment'), 0) AS repayments,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'loan_disbursement'), 0) AS disbursed,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'borrowing'), 0) AS borrowings,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'borrowing_repayment'), 0) AS borrowing_repayments,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'expense'), 0) AS expenses,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'withdrawal'), 0) AS withdrawals
        FROM transactions
    """)[0]

    fees = db.execute("""
        SELECT COALESCE(SUM(amount) FILTER (WHERE NOT is_refunded), 0) AS unrefunded
        FROM fees
    """)[0]
    bank_charges = dec(fees['unrefunded'])

    cash = (
        contributions_total + dec(tx['repayments']) + dec(tx['borrowings'])
        - dec(tx['disbursed']) - dec(tx['borrowing_repayments'])
        - dec(tx['expenses']) - dec(tx['withdrawals']) - bank_charges
    )

    inc = db.execute(SHAREABLE_INCOME_SQL)[0]
    rollover_interest = dec(inc['rollover_interest'])
    current_interest = dec(inc['current_interest'])
    overpayments = dec(inc['overpayments'])
    interest_total = rollover_interest + current_interest

    pool = cash + outstanding
    return {
        'cash_at_hand': cash,
        'contributions_total': contributions_total,
        'bank_charges': bank_charges,
        'rollover_interest': rollover_interest,
        'current_interest': current_interest,
        'interest_total': interest_total,
        'overpayments': overpayments,
        'shareable_interest': interest_total,
        'shareable_with_overpayments': interest_total + overpayments,
        'lent_out_pct': float(outstanding / pool * 100) if pool > 0 else 0,
    }

# Share dividend based of amount contributed
# def dividend_preview(db, pool):
#     """Pro-rata split of `pool` by each member's total contributions."""
#     rows = db.execute("""
#         SELECT m.id, m.full_name, COALESCE(SUM(c.amount), 0) AS contributed
#         FROM members m
#         JOIN contributions c ON c.member_id = m.id
#         GROUP BY m.id, m.full_name
#         ORDER BY contributed DESC, m.full_name
#     """)
#     total = sum((dec(r['contributed']) for r in rows), ZERO)
#     out = []
#     for r in rows:
#         contributed = dec(r['contributed'])
#         share = contributed / total if total > 0 else ZERO  
#         out.append({
#             'name': r['full_name'],
#             'contributed': contributed,
#             'share_pct': float(share * 100),
#             'dividend': (pool * share).quantize(KOBO, rounding=ROUND_HALF_UP),
#         })
#     return out, total
# Share Dividend equally amongst all members
def dividend_preview(db, pool):
    """Equal split of `pool` across members."""
    rows = db.execute("""
        SELECT m.id, m.full_name, COALESCE(SUM(c.amount), 0) AS contributed
        FROM members m
        LEFT JOIN contributions c ON c.member_id = m.id
        GROUP BY m.id, m.full_name
        ORDER BY m.full_name
    """)
    total = sum((dec(r['contributed']) for r in rows), ZERO)
    member_count = len(rows)
    equal_share = Decimal(1) / Decimal(member_count) if member_count > 0 else ZERO
    equal_pct = float(equal_share * 100) if member_count > 0 else 0.0

    out = []
    for r in rows:
        contributed = dec(r['contributed'])
        out.append({
            'name': r['full_name'],
            'contributed': contributed,
            'share_pct': equal_pct,
            'dividend': (pool * equal_share).quantize(KOBO, rounding=ROUND_HALF_UP),
        })
    return out, total


def reconciliation(db):
    """Ledger repayments should equal what the loan records say was repaid."""
    row = db.execute("""
        SELECT
            (SELECT COALESCE(SUM(amount), 0) FROM transactions
              WHERE transaction_type = 'repayment' AND reference_table = 'loans') AS ledger,
            (SELECT COALESCE(SUM(amount_paid), 0) FROM loans)
          + (SELECT COALESCE(SUM(amount_paid), 0) FROM roll_over) AS loan_side
    """)[0]
    ledger, loan_side = dec(row['ledger']), dec(row['loan_side'])
    diff = ledger - loan_side
    return {'ledger': ledger, 'loan_side': loan_side, 'diff': diff, 'ok': abs(diff) < KOBO}


def month_options(db, today):
    row = db.execute("""
        SELECT LEAST(
            (SELECT MIN(contribution_date) FROM contributions),
            (SELECT MIN(created_at)::date FROM transactions)
        ) AS earliest
    """)[0]
    earliest = row['earliest']
    first_this = today.replace(day=1)
    earliest = earliest.replace(day=1) if earliest else add_months(first_this, -11)
    span = (first_this.year - earliest.year) * 12 + first_this.month - earliest.month
    span = max(11, min(span, 59))
    return [
        {'value': m.strftime('%Y-%m'), 'label': m.strftime('%B %Y')}
        for m in (add_months(first_this, -i) for i in range(span + 1))
    ]


# ── Detail tables for the selected month ──

def fetch_contributions(db, start, end):
    return db.execute("""
        SELECT m.full_name AS member_name, c.amount, c.payment_method,
               c.reference, c.contribution_date, c.notes
        FROM contributions c
        JOIN members m ON c.member_id = m.id
        WHERE c.contribution_date >= %s AND c.contribution_date < %s
        ORDER BY c.contribution_date DESC, c.id DESC
    """, start, end)


def fetch_disbursements(db, start, end):
    """
    Built from the ledger, not from loans.loan_start_date. A rollover resets
    loan_start_date and overwrites principal, so using the loans table would
    count every rolled-over loan as new money lent out.
    """
    status = live_status_sql('l')
    return db.execute(f"""
        SELECT
            l.id AS loan_id,
            b.full_name AS borrower_name,
            t.amount AS disbursed,
            t.created_at,
            l.interest_rate,
            GREATEST(l.total_repayable - l.amount_paid, 0) AS balance_now,
            l.due_date,
            {status} AS status,
            (SELECT COUNT(*) FROM roll_over r WHERE r.loan_id = l.id) AS rollovers
        FROM transactions t
        JOIN loans l ON l.id = t.reference_id
        JOIN borrowers b ON b.id = l.borrower_id
        WHERE t.transaction_type = 'loan_disbursement'
          AND t.reference_table = 'loans'
          AND t.created_at >= %s AND t.created_at < %s
        ORDER BY t.created_at DESC
    """, start, end)


def fetch_repayments(db, start, end):
    status = live_status_sql('l')
    return db.execute(
        "WITH " + PAYMENT_INTEREST_CTES + f"""
        SELECT
            l.id AS loan_id,
            b.full_name AS borrower_name,
            pi.amount,
            pi.interest_part,
            pi.amount - pi.interest_part AS principal_part,
            pi.created_at,
            GREATEST(l.total_repayable - l.amount_paid, 0) AS balance_now,
            {status} AS status
        FROM payment_interest pi
        JOIN loans l ON l.id = pi.loan_id
        JOIN borrowers b ON b.id = l.borrower_id
        WHERE pi.created_at >= %s AND pi.created_at < %s
        ORDER BY pi.created_at DESC
    """, start, end)


def fetch_rollovers(db, start, end):
    return db.execute("""
        SELECT
            ro.loan_id,
            b.full_name AS borrower_name,
            ro.roll_num,
            ro.amount_paid,
            ro.amount_rolled,
            ro.interest_rate,
            ro.new_interest,
            ro.new_repayable,
            ro.rollover_date
        FROM roll_over ro
        JOIN loans l ON l.id = ro.loan_id
        JOIN borrowers b ON b.id = l.borrower_id
        WHERE ro.rollover_date >= %s AND ro.rollover_date < %s
        ORDER BY ro.created_at DESC
    """, start, end)


# ═════════════════════════════════════════════════════════════════════════════
# Page
# ═════════════════════════════════════════════════════════════════════════════
>>>>>>> master

@reports_bp.route('/reports')
@login_required
def view_reports():
    db = get_db()
<<<<<<< HEAD

    # Default to current month if no param provided
    month_str = request.args.get('month', date.today().strftime('%Y-%m'))

    try:
        first_day, last_day = get_month_range(month_str)
    except ValueError:
        flash("Invalid month format.", "error")
        month_str = date.today().strftime('%Y-%m')
        first_day, last_day = get_month_range(month_str)

    # ── Summary cards ──

    res_contributions = db.execute("""
        SELECT
            COALESCE(SUM(amount), 0) as total,
            COUNT(*) as count
        FROM contributions
        WHERE contribution_date >= %s AND contribution_date < %s
    """, first_day, last_day)
    contrib_summary = res_contributions[0]

    res_disbursed = db.execute("""
        SELECT
            COALESCE(SUM(principal), 0) as total,
            COUNT(*) as count
        FROM loans
        WHERE loan_start_date >= %s AND loan_start_date < %s
    """, first_day, last_day)
    disbursed_summary = res_disbursed[0]

    res_repayments = db.execute("""
        SELECT
            COALESCE(SUM(amount), 0) as total,
            COUNT(*) as count
        FROM transactions
        WHERE transaction_type = 'repayment'
        AND created_at >= %s AND created_at < %s
    """, first_day, last_day)
    repayment_summary = res_repayments[0]

    res_interest = db.execute("""
        SELECT COALESCE(SUM(interest_amount), 0) as total
        FROM loans
        WHERE loan_start_date >= %s AND loan_start_date < %s
    """, first_day, last_day)
    interest_earned = res_interest[0]['total']

    res_fees = db.execute("""
        SELECT COALESCE(SUM(amount), 0) as total
        FROM fees
        WHERE created_at >= %s AND created_at < %s
    """, first_day, last_day)
    fees_collected = res_fees[0]['total']

    net_movement = (
        float(contrib_summary['total']) +
        float(repayment_summary['total']) -
        float(disbursed_summary['total'])
    )

    # ── Contributions breakdown ──
    contributions = db.execute("""
        SELECT
            m.full_name as member_name,
            c.amount,
            c.payment_method,
            c.reference,
            c.contribution_date,
            c.notes
        FROM contributions c
        JOIN members m ON c.member_id = m.id
        WHERE c.contribution_date >= %s AND c.contribution_date < %s
        ORDER BY c.contribution_date DESC
    """, first_day, last_day)

    for row in contributions:
        if row['contribution_date']:
            row['contribution_date'] = (
                row['contribution_date'].strftime('%d-%m-%Y')
                if not isinstance(row['contribution_date'], str)
                else row['contribution_date']
            )

    # ── Loans disbursed ──
    loans_disbursed = db.execute("""
        SELECT
            b.full_name as borrower_name,
            l.principal,
            l.interest_rate,
            l.interest_amount,
            l.total_repayable,
            l.balance_remaining,
            l.loan_start_date,
            l.due_date,
            l.status
        FROM loans l
        JOIN borrowers b ON l.borrower_id = b.id
        WHERE l.loan_start_date >= %s AND l.loan_start_date < %s
        ORDER BY l.loan_start_date DESC
    """, first_day, last_day)

    for row in loans_disbursed:
        for col in ['loan_start_date', 'due_date']:
            if row[col]:
                row[col] = (
                    row[col].strftime('%d-%m-%Y')
                    if not isinstance(row[col], str)
                    else row[col]
                )

    # ── Repayments ──
    repayments = db.execute("""
        SELECT
            b.full_name as borrower_name,
            t.amount,
            t.description,
            t.created_at,
            l.balance_remaining,
            l.status
        FROM transactions t
        JOIN loans l ON t.reference_id = l.id
        JOIN borrowers b ON l.borrower_id = b.id
        WHERE t.transaction_type = 'repayment'
        AND t.reference_table = 'loans'
        AND t.created_at >= %s AND t.created_at < %s
        ORDER BY t.created_at DESC
    """, first_day, last_day)

    for row in repayments:
        if row['created_at']:
            row['created_at'] = (
                row['created_at'].strftime('%d-%m-%Y %H:%M')
                if not isinstance(row['created_at'], str)
                else row['created_at']
            )

    # Build list of last 12 months for the month selector
    today = date.today()
    month_options = []
    for i in range(12):
        m = today.month - i
        y = today.year
        while m <= 0:
            m += 12
            y -= 1
        month_options.append({
            'value': f'{y}-{m:02d}',
            'label': datetime(y, m, 1).strftime('%B %Y')
        })

    return render_template('reports.html',
        active_page='reports',
        month_str=month_str,
        month_label=datetime.strptime(month_str, '%Y-%m').strftime('%B %Y'),
        month_options=month_options,
        contrib_summary=contrib_summary,
        disbursed_summary=disbursed_summary,
        repayment_summary=repayment_summary,
        interest_earned=interest_earned,
        fees_collected=fees_collected,
        net_movement=net_movement,
        contributions=contributions,
        loans_disbursed=loans_disbursed,
        repayments=repayments
    )


# ── CSV Download endpoints ──
=======
    today = date.today()

    raw_month = request.args.get('month', today.strftime('%Y-%m'))
    start, end, valid = month_window(raw_month)
    if not valid:
        flash("Invalid month format. Showing the current month.", "error")

    basis = request.args.get('basis', 'interest')
    if basis not in ('interest', 'with_overpayments'):
        basis = 'interest'

    try:
        current = period_summary(db, start, end)
        previous = period_summary(db, add_months(start, -1), start)

        trend_end = start if start <= today.replace(day=1) else today.replace(day=1)
        trend = monthly_trend(db, trend_end)

        portfolio = portfolio_snapshot(db)
        fund = fund_position(db, portfolio['outstanding'])

        pool = fund['shareable_with_overpayments'] if basis == 'with_overpayments' else fund['shareable_interest']
        dividends, dividend_base = dividend_preview(db, pool)

        context = dict(
            active_page='reports',
            month_str=start.strftime('%Y-%m'),
            month_label=start.strftime('%B %Y'),
            prev_month=add_months(start, -1).strftime('%Y-%m'),
            prev_month_label=add_months(start, -1).strftime('%b %Y'),
            next_month=end.strftime('%Y-%m') if end <= today else None,
            month_options=month_options(db, today),
            current=current,
            previous=previous,
            deltas=build_deltas(current, previous),
            trend=trend,
            portfolio=portfolio,
            fund=fund,
            basis=basis,
            dividend_pool=pool,
            dividends=dividends,
            dividend_base=dividend_base,
            recon=reconciliation(db),
            contributions=fetch_contributions(db, start, end),
            disbursements=fetch_disbursements(db, start, end),
            repayments=fetch_repayments(db, start, end),
            rollovers=fetch_rollovers(db, start, end),
        )
    except Exception as e:
        flash(f"Could not build the report: {e}", "error")
        return render_template('reports.html', active_page='reports', report_failed=True,
                               month_str=start.strftime('%Y-%m'),
                               month_label=start.strftime('%B %Y'))

    return render_template('reports.html', report_failed=False, **context)


# ═════════════════════════════════════════════════════════════════════════════
# CSV downloads
# ═════════════════════════════════════════════════════════════════════════════

def csv_safe(value):
    """Stop spreadsheet apps treating user-typed text as a formula."""
    if isinstance(value, str) and value[:1] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + value
    return value


def csv_response(filename, header, rows):
    out = io.StringIO()
    out.write('\ufeff')  # BOM so Excel shows ₦ correctly
    writer = csv.writer(out)
    writer.writerow(header)
    for row in rows:
        writer.writerow([csv_safe(v) for v in row])
    return Response(
        out.getvalue(),
        mimetype='text/csv',
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


def _download_window():
    start, end, _ = month_window(request.args.get('month', date.today().strftime('%Y-%m')))
    return start, end, start.strftime('%B_%Y')

>>>>>>> master

@reports_bp.route('/reports/download/contributions')
@login_required
def download_contributions():
<<<<<<< HEAD
    db = get_db()
    month_str = request.args.get('month', date.today().strftime('%Y-%m'))
    first_day, last_day = get_month_range(month_str)
    month_label = datetime.strptime(month_str, '%Y-%m').strftime('%B_%Y')

    rows = db.execute("""
        SELECT
            m.full_name as member_name,
            c.amount,
            c.payment_method,
            c.reference,
            c.contribution_date,
            c.notes
        FROM contributions c
        JOIN members m ON c.member_id = m.id
        WHERE c.contribution_date >= %s AND c.contribution_date < %s
        ORDER BY c.contribution_date DESC
    """, first_day, last_day)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Member Name', 'Amount (₦)', 'Payment Method', 'Reference', 'Date', 'Notes'])
    for row in rows:
        writer.writerow([
            row['member_name'],
            row['amount'],
            row['payment_method'] or '',
            row['reference'] or '',
            str(row['contribution_date']),
            row['notes'] or ''
        ])

    output.seek(0)
    return Response(
        output,
        mimetype='text/csv',
        headers={"Content-Disposition": f"attachment; filename=contributions_{month_label}.csv"}
=======
    start, end, label = _download_window()
    rows = fetch_contributions(get_db(), start, end)
    return csv_response(
        f"contributions_{label}.csv",
        ['Member Name', 'Amount (₦)', 'Payment Method', 'Reference', 'Date', 'Notes'],
        [[r['member_name'], r['amount'], r['payment_method'] or '', r['reference'] or '',
          r['contribution_date'], r['notes'] or ''] for r in rows]
>>>>>>> master
    )


@reports_bp.route('/reports/download/loans')
@login_required
def download_loans():
<<<<<<< HEAD
    db = get_db()
    month_str = request.args.get('month', date.today().strftime('%Y-%m'))
    first_day, last_day = get_month_range(month_str)
    month_label = datetime.strptime(month_str, '%Y-%m').strftime('%B_%Y')

    rows = db.execute("""
        SELECT
            b.full_name as borrower_name,
            l.principal,
            l.interest_rate,
            l.interest_amount,
            l.total_repayable,
            l.balance_remaining,
            l.loan_start_date,
            l.due_date,
            l.status
        FROM loans l
        JOIN borrowers b ON l.borrower_id = b.id
        WHERE l.loan_start_date >= %s AND l.loan_start_date < %s
        ORDER BY l.loan_start_date DESC
    """, first_day, last_day)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'Borrower', 'Principal (₦)', 'Interest Rate (%)',
        'Interest (₦)', 'Total Repayable (₦)', 'Balance (₦)',
        'Start Date', 'Due Date', 'Status'
    ])
    for row in rows:
        writer.writerow([
            row['borrower_name'],
            row['principal'],
            row['interest_rate'],
            row['interest_amount'],
            row['total_repayable'],
            row['balance_remaining'],
            str(row['loan_start_date']),
            str(row['due_date']),
            row['status']
        ])

    output.seek(0)
    return Response(
        output,
        mimetype='text/csv',
        headers={"Content-Disposition": f"attachment; filename=loans_{month_label}.csv"}
=======
    start, end, label = _download_window()
    rows = fetch_disbursements(get_db(), start, end)
    return csv_response(
        f"loans_{label}.csv",
        ['Loan', 'Borrower', 'Amount Disbursed (₦)', 'Interest Rate (%)', 'Disbursed On',
         'Balance Now (₦)', 'Due Date', 'Status', 'Times Rolled Over'],
        [[f"STW-{r['loan_id']:04d}-LO", r['borrower_name'], r['disbursed'], r['interest_rate'],
          r['created_at'], r['balance_now'], r['due_date'], r['status'], r['rollovers']] for r in rows]
>>>>>>> master
    )


@reports_bp.route('/reports/download/repayments')
@login_required
def download_repayments():
<<<<<<< HEAD
    db = get_db()
    month_str = request.args.get('month', date.today().strftime('%Y-%m'))
    first_day, last_day = get_month_range(month_str)
    month_label = datetime.strptime(month_str, '%Y-%m').strftime('%B_%Y')

    rows = db.execute("""
        SELECT
            b.full_name as borrower_name,
            t.amount,
            t.created_at,
            l.balance_remaining,
            l.status
        FROM transactions t
        JOIN loans l ON t.reference_id = l.id
        JOIN borrowers b ON l.borrower_id = b.id
        WHERE t.transaction_type = 'repayment'
        AND t.reference_table = 'loans'
        AND t.created_at >= %s AND t.created_at < %s
        ORDER BY t.created_at DESC
    """, first_day, last_day)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Borrower', 'Amount Paid (₦)', 'Date', 'Remaining Balance (₦)', 'Loan Status'])
    for row in rows:
        writer.writerow([
            row['borrower_name'],
            row['amount'],
            str(row['created_at']),
            row['balance_remaining'],
            row['status']
        ])

    output.seek(0)
    return Response(
        output,
        mimetype='text/csv',
        headers={"Content-Disposition": f"attachment; filename=repayments_{month_label}.csv"}
    )
=======
    start, end, label = _download_window()
    rows = fetch_repayments(get_db(), start, end)
    return csv_response(
        f"repayments_{label}.csv",
        ['Loan', 'Borrower', 'Amount Paid (₦)', 'Interest Portion (₦)', 'Principal Portion (₦)',
         'Date', 'Loan Balance Now (₦)', 'Loan Status'],
        [[f"STW-{r['loan_id']:04d}-LO", r['borrower_name'], r['amount'], r['interest_part'],
          r['principal_part'], r['created_at'], r['balance_now'], r['status']] for r in rows]
    )


@reports_bp.route('/reports/download/rollovers')
@login_required
def download_rollovers():
    start, end, label = _download_window()
    rows = fetch_rollovers(get_db(), start, end)
    return csv_response(
        f"rollovers_{label}.csv",
        ['Loan', 'Borrower', 'Rollover #', 'Paid Before Rollover (₦)', 'Amount Rolled (₦)',
         'Rate (%)', 'New Interest (₦)', 'New Repayable (₦)', 'Date'],
        [[f"STW-{r['loan_id']:04d}-LO", r['borrower_name'], r['roll_num'], r['amount_paid'],
          r['amount_rolled'], r['interest_rate'], r['new_interest'], r['new_repayable'],
          r['rollover_date']] for r in rows]
    )
>>>>>>> master
