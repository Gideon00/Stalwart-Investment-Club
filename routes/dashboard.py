
from datetime import date
from decimal import Decimal

from flask import Blueprint, flash, render_template, request, session

from helpers import get_db, login_required
from routes.reports import (
    PAYMENT_INTEREST_CTES,
    ZERO,
    add_months,
    dec,
    fund_position,
    portfolio_snapshot,
    reconciliation,
)

dashboard_bp = Blueprint('dashboard', __name__)

RANGES = {'6': ('Last 6 months', 6), '12': ('Last 12 months', 12), 'all': ('All time', None)}


# ═════════════════════════════════════════════════════════════════════════════
# Club worth over time
# ═════════════════════════════════════════════════════════════════════════════

def worth_series(db, today):
    """
    Club worth at the end of every month since the club started.

    Same definition as fund_position() in reports.py:
        contributions + interest collected + overpayments
        - expenses - withdrawals - unrefunded fees
    Borrowed money is left out entirely: it adds to cash but is a debt, not
    something members own.
    """
    delta = {}

    def add(ym, amount):
        delta[ym] = delta.get(ym, ZERO) + dec(amount)

    for r in db.execute("""
        SELECT to_char(contribution_date, 'YYYY-MM') AS ym, SUM(amount) AS total
        FROM contributions GROUP BY 1
    """):
        add(r['ym'], r['total'])

    for r in db.execute("""
        SELECT
            to_char(created_at, 'YYYY-MM') AS ym,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'expense'), 0) AS expenses,
            COALESCE(SUM(amount) FILTER (WHERE transaction_type = 'withdrawal'), 0) AS withdrawals
        FROM transactions GROUP BY 1
    """):
        add(r['ym'], -dec(r['expenses']) - dec(r['withdrawals']))

    for r in db.execute(
        "WITH " + PAYMENT_INTEREST_CTES + """
        SELECT to_char(created_at, 'YYYY-MM') AS ym, SUM(interest_part) AS total
        FROM payment_interest GROUP BY 1
    """):
        add(r['ym'], r['total'])

    # An overpayment is booked in the month of that loan's last repayment.
    for r in db.execute("""
        SELECT to_char(MAX(t.created_at), 'YYYY-MM') AS ym,
               l.amount_paid - l.total_repayable AS over
        FROM loans l
        JOIN transactions t
          ON t.reference_id = l.id
         AND t.reference_table = 'loans'
         AND t.transaction_type = 'repayment'
        WHERE l.amount_paid > l.total_repayable
        GROUP BY l.id, l.amount_paid, l.total_repayable
    """):
        add(r['ym'], r['over'])

    for r in db.execute("""
        SELECT to_char(created_at, 'YYYY-MM') AS ym, SUM(amount) AS total
        FROM fees WHERE NOT is_refunded GROUP BY 1
    """):
        add(r['ym'], -dec(r['total']))

    if not delta:
        return []

    first_ym = min(delta)
    cursor = date(int(first_ym[:4]), int(first_ym[5:7]), 1)
    this_month = today.replace(day=1)

    running, series = ZERO, []
    while cursor <= this_month:
        key = cursor.strftime('%Y-%m')
        running += delta.get(key, ZERO)
        series.append({'key': key, 'label': cursor.strftime('%b'),
                       'full_label': cursor.strftime('%B %Y'),
                       'year': cursor.strftime('%y'), 'value': running})
        cursor = add_months(cursor, 1)
    return series


def compact_naira(value):
    value = float(value)
    sign = '-' if value < 0 else ''
    v = abs(value)
    if v >= 1_000_000_000:
        return f"{sign}₦{v / 1_000_000_000:.1f}B"
    if v >= 1_000_000:
        return f"{sign}₦{v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"{sign}₦{v / 1_000:.0f}k"
    return f"{sign}₦{v:.0f}"


def build_chart(points):
    """Turn a list of monthly values into ready-to-draw SVG geometry."""
    if len(points) < 2:
        return None

    W, H = 640, 240
    left, right, top, bottom = 64, 16, 16, 34
    plot_w, plot_h = W - left - right, H - top - bottom

    values = [float(p['value']) for p in points]
    lo, hi = min(values), max(values)
    if hi == lo:
        hi, lo = hi + 1, lo - 1
    pad = (hi - lo) * 0.1
    lo, hi = lo - pad, hi + pad

    def y_of(v):
        return top + (hi - v) / (hi - lo) * plot_h

    n = len(points)
    coords = []
    for i, p in enumerate(points):
        x = left + i * plot_w / (n - 1)
        coords.append({
            'x': round(x, 1),
            'y': round(y_of(float(p['value'])), 1),
            'label': p['label'],
            'year': p['year'],
            'full_label': p['full_label'],
            'value': p['value'],
        })

    line = ' '.join(f"{'M' if i == 0 else 'L'}{c['x']},{c['y']}" for i, c in enumerate(coords))
    base = top + plot_h
    area = f"{line} L{coords[-1]['x']},{base} L{coords[0]['x']},{base} Z"

    grid = []
    for i in range(4):
        v = lo + (hi - lo) * i / 3
        grid.append({'y': round(y_of(v), 1), 'label': compact_naira(v)})

    # Label roughly six months, always including the latest one.
    step = -(-n // 6)
    shown = set(range(0, n, step))
    shown.add(n - 1)
    middle = [i for i in shown if i not in (0, n - 1)]
    if middle and n - 1 - max(middle) < 2:
        shown.discard(max(middle))
    for i, c in enumerate(coords):
        c['show_label'] = i in shown

    first, last = points[0]['value'], points[-1]['value']
    change = last - first
    return {
        'w': W, 'h': H, 'left': left, 'right': W - right, 'base': base,
        'line': line, 'area': area, 'points': coords, 'grid': grid,
        'change': change,
        'change_pct': float(change / first * 100) if first > 0 else None,
    }


# ═════════════════════════════════════════════════════════════════════════════
# Page
# ═════════════════════════════════════════════════════════════════════════════

@dashboard_bp.route('/dashboard')
@login_required
def view_dashboard():
    db = get_db()
    today = date.today()

    range_key = request.args.get('range', '12')
    if range_key not in RANGES:
        range_key = '12'

    full_name = (session.get('full_name') or session.get('username') or '').strip()
    first_name = full_name.split()[0] if full_name else 'there'

    try:
        portfolio = portfolio_snapshot(db)
        fund = fund_position(db, portfolio['outstanding'])

        series = worth_series(db, today)
        limit = RANGES[range_key][1]
        chart = build_chart(series[-limit:] if limit else series)

        segs = {s['key']: s for s in portfolio['segments']}
        worth = fund['club_worth']
        cash_share = float(fund['cash_at_hand'] / worth * 100) if worth > 0 else 0
        cash_share = max(0, min(round(cash_share), 100))

        recent_activity = db.execute("""
            SELECT t.transaction_type, t.amount, t.description, t.created_at,
                   m.full_name AS actor_name
            FROM transactions t
            LEFT JOIN members m ON t.created_by = m.id
            ORDER BY t.created_at DESC, t.id DESC
            LIMIT 6
        """)

        member_count = db.execute(
            "SELECT COUNT(*) AS count FROM members WHERE status = 'active'"
        )[0]['count']

        context = dict(
            failed=False,
            first_name=first_name,
            member_count=member_count,
            fund=fund,
            portfolio=portfolio,
            segs=segs,
            live_loans=sum(s['count'] for s in portfolio['segments']),
            late_count=segs['overdue']['count'] + segs['defaulted']['count'],
            cash_share=cash_share,
            chart=chart,
            range_key=range_key,
            ranges=RANGES,
            recon=reconciliation(db),
            recent_activity=recent_activity,
        )
    except Exception as e:
        flash(f"Could not load the dashboard: {e}", "error")
        context = dict(failed=True, first_name=first_name)

    return render_template(
        'dashboard.html',
        active_page='dashboard',
        today=today.strftime('%B %d, %Y'),
        **context
    )

