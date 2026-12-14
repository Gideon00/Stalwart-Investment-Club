from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from flask import (Blueprint, current_app, flash, redirect, render_template,
                   request, session, url_for)

from helpers import admin_required, get_db, login_required

loans_bp = Blueprint('loans', __name__)

# ── Club rules, in one place ────────────────────────────────────────────────
MONEY = Decimal('0.01')
LOAN_TERM_DAYS = 30            # a loan (or a rolled-over loan) is due 30 days after it starts
DEFAULT_AFTER_DAYS = 33        # more than this many days past due = defaulted
STAMP_DUTY_THRESHOLD = Decimal('9999')   # stamp duty applies when principal is above this
STAMP_DUTY_AMOUNT = Decimal('50.00')
MAX_AMOUNT = Decimal('9999999999999.99')   # fits NUMERIC(15, 2)
MAX_RATE = Decimal('100')


# ═════════════════════════════════════════════════════════════════════════════
# Helpers
# ═════════════════════════════════════════════════════════════════════════════

class UserError(Exception):
    """Something the person can fix. Shown as-is, then we redirect."""

    def __init__(self, message, endpoint=None, **values):
        super().__init__(message)
        self.endpoint = endpoint
        self.values = values


@contextmanager
def transaction(db):
    """
    All-or-nothing writes:

        with transaction(db):
            db.execute(...)
            db.execute(...)

    If anything inside raises, every write is undone. CS50's SQL closes its
    connection when the database itself reports an error, so after a failed
    transaction do not reuse that `db` in the same request: flash and redirect.
    """
    db.execute("BEGIN")
    try:
        yield
        db.execute("COMMIT")
    except Exception:
        try:
            db.execute("ROLLBACK")
        except Exception:
            pass   # connection already closed; PostgreSQL has rolled back
        raise


def to_money(value):
    """Database numbers arrive as float (CS50 converts them), so go via str."""
    return Decimal(str(value if value is not None else 0)).quantize(MONEY, rounding=ROUND_HALF_UP)


def db_num(value):
    """CS50's SQL can't take Decimal parameters; pass money as text."""
    return str(value)


def parse_amount(raw, label):
    text = (raw or '').replace(',', '').replace('₦', '').strip()
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise UserError(f"{label} must be a number.")
    if not value.is_finite():
        raise UserError(f"{label} must be a number.")
    value = value.quantize(MONEY, rounding=ROUND_HALF_UP)
    if value <= 0:
        raise UserError(f"{label} must be greater than zero.")
    if value > MAX_AMOUNT:
        raise UserError(f"{label} is too large.")
    return value


def parse_rate(raw):
    text = (raw or '').replace('%', '').strip()
    try:
        value = Decimal(text or '0')
    except InvalidOperation:
        raise UserError("Interest rate must be a number.")
    if not value.is_finite() or value < 0 or value > MAX_RATE:
        raise UserError(f"Interest rate must be between 0 and {MAX_RATE}.")
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def resolve_loan_status(amount_paid, total_repayable, due_date):
    """
    completed  nothing left to pay
    active     owing, and not yet past the due date
    overdue    past due by up to DEFAULT_AFTER_DAYS days
    defaulted  past due by more than DEFAULT_AFTER_DAYS days

    Accepts numbers, Decimals or floats, and a date or a 'YYYY-MM-DD' string.
    """
    balance = Decimal(str(total_repayable)) - Decimal(str(amount_paid))

    if balance <= 0:
        return 'completed'

    if isinstance(due_date, str):
        due = datetime.strptime(due_date, '%Y-%m-%d').date()
    else:
        due = due_date

    today = date.today()
    if today > due:
        return 'defaulted' if (today - due).days > DEFAULT_AFTER_DAYS else 'overdue'
    return 'active'


def status_case_sql():
    """The same rules as resolve_loan_status, for use inside one UPDATE."""
    today = f"DATE '{date.today().isoformat()}'"      # generated here, never user input
    return f"""(CASE
        WHEN total_repayable - amount_paid <= 0 THEN 'completed'
        WHEN {today} > due_date + {DEFAULT_AFTER_DAYS} THEN 'defaulted'
        WHEN {today} > due_date THEN 'overdue'
        ELSE 'active'
    END)"""


def sync_loan_statuses(db):
    """Bring loans.status up to date in a single statement."""
    case = status_case_sql()
    db.execute(f"UPDATE loans SET status = {case} WHERE status IS DISTINCT FROM {case}")


def fmt_date(value, fmt='%d-%m-%Y'):
    """Safely format a date or datetime — handles both objects and strings."""
    if not value:
        return ''
    if isinstance(value, (date, datetime)):
        return value.strftime(fmt)
    try:
        return datetime.strptime(str(value).split('.')[0], '%Y-%m-%d %H:%M:%S').strftime(fmt)
    except ValueError:
        try:
            return datetime.strptime(str(value), '%Y-%m-%d').strftime(fmt)
        except ValueError:
            return str(value)


# ═════════════════════════════════════════════════════════════════════════════
# Loan list
# ═════════════════════════════════════════════════════════════════════════════

@loans_bp.route('/loans')
@login_required
def view_loans():
    try:
        db = get_db()

        # One statement keeps every status current before we read anything.
        sync_loan_statuses(db)

        raw_loans = db.execute("""
            SELECT
                l.id AS loan_id,
                b.full_name AS borrower_name,
                l.principal,
                l.interest_rate,
                l.total_repayable,
                l.amount_paid,
                l.balance_remaining,
                l.due_date,
                l.status
            FROM loans l
            JOIN borrowers b ON l.borrower_id = b.id
            WHERE l.status != 'completed'
            ORDER BY l.due_date ASC, l.id ASC
        """)

        total_portfolio_sum = sum(to_money(r['balance_remaining']) for r in raw_loans)

        processed_portfolio = []

        for loan_dict in raw_loans:
            status_lower = loan_dict['status'].lower()
            amount_paid = loan_dict['amount_paid']
            total_repayable = loan_dict['total_repayable']

            progress_percentage = (
                min(100, max(0, int((amount_paid / total_repayable) * 100)))
                if total_repayable > 0 else 0
            )

            due_formatted = fmt_date(loan_dict['due_date'])

            if status_lower == 'overdue':
                border_color = "border-error"
                status_class = "bg-error-container text-on-error-container border-error/20"
                progress_class = "bg-error"
                icon = "warning"
                date_label = f"Due: {due_formatted}"
            elif status_lower == 'defaulted':
                border_color = "border-outline"
                status_class = "bg-inverse-surface text-inverse-on-surface"
                progress_class = "bg-outline"
                icon = "gavel"
                date_label = f"Breached: {due_formatted}"
            else:
                border_color = "border-primary"
                status_class = "bg-primary-fixed text-primary border-primary/20"
                progress_class = "bg-primary"
                icon = "account_balance_wallet"
                date_label = f"Due: {due_formatted}"

            processed_portfolio.append({
                "raw_id": loan_dict['loan_id'],
                "id": f"STW-{loan_dict['loan_id']:04d}-LO",
                "name": loan_dict['borrower_name'],
                "status": loan_dict['status'].title(),
                "amount": loan_dict['principal'],
                "paid": amount_paid,
                "balance": loan_dict['balance_remaining'],
                "rate": f"{loan_dict['interest_rate']}% APR",
                "progress": f"{progress_percentage}%",
                "border_color": border_color,
                "status_class": status_class,
                "progress_class": progress_class,
                "icon": icon,
                "date_label": date_label
            })
        # Already ordered by due date (soonest first) by the query.

        return render_template(
            'loans.html',
            active_page='loans',
            loans=processed_portfolio,
            total_balance=float(total_portfolio_sum)
        )

    except Exception as e:
        current_app.logger.exception("view_loans failed")
        flash(f"Failed to load loans: {str(e)}", "error")
        return render_template('loans.html', active_page='loans', loans=[], total_balance=0.0)


# ═════════════════════════════════════════════════════════════════════════════
# New loan
# ═════════════════════════════════════════════════════════════════════════════

@loans_bp.route('/loans/add', methods=['GET', 'POST'])
@admin_required
def add_loan():
    db = get_db()

    if request.method == 'POST':
        try:
            # ── Validate everything first; nothing is written yet ──────────
            principal = parse_amount(request.form.get('principal'), "Principal")
            interest_rate = parse_rate(request.form.get('interest_rate'))
            is_existing = request.form.get('is_existing') == 'true'

            borrower_id = None
            new_borrower = None

            if is_existing:
                borrower_id = request.form.get('borrower_id', type=int)
                if not borrower_id:
                    raise UserError("Please select a borrower.")

                res_borrower = db.execute(
                    "SELECT full_name FROM borrowers WHERE id = %s", borrower_id
                )
                if not res_borrower:
                    raise UserError("Selected borrower does not exist.")
                borrower_name = res_borrower[0]['full_name']

                # Guard against a double-click or a retry after a slow page.
                recent = db.execute("""
                    SELECT id FROM loans
                    WHERE borrower_id = %s AND principal = %s
                      AND created_at > NOW() - INTERVAL '2 minutes'
                """, borrower_id, db_num(principal))
                if recent:
                    raise UserError(
                        f"A loan of ₦{principal:,.2f} for {borrower_name} was just recorded. "
                        "Check the loans list before adding it again."
                    )
            else:
                borrower_name = request.form.get('full_name', '').strip().title()
                phone = request.form.get('phone', '').strip()
                if not borrower_name:
                    raise UserError("Borrower name is required.")

                if phone and db.execute("SELECT id FROM borrowers WHERE phone = %s", phone):
                    raise UserError("A borrower with this phone number already exists.")

                new_borrower = (
                    borrower_name,
                    phone,
                    request.form.get('address', '').strip(),
                    request.form.get('occupation', '').strip(),
                    request.form.get('guarantor_name', '').strip().title(),
                    request.form.get('guarantor_phone', '').strip(),
                )

            interest_amount = (principal * interest_rate / Decimal('100')).quantize(MONEY, rounding=ROUND_HALF_UP)
            total_repayable = principal + interest_amount
            loan_start_date = date.today()
            due_date = loan_start_date + timedelta(days=LOAN_TERM_DAYS)
            user_id = session.get('user_id')

            # ── Write everything, or nothing ───────────────────────────────
            with transaction(db):
                if new_borrower:
                    borrower_id = db.execute("""
                        INSERT INTO borrowers (
                            full_name, phone, address, occupation, guarantor_name, guarantor_phone
                        ) VALUES (%s, %s, %s, %s, %s, %s)
                    """, *new_borrower)

                new_loan_id = db.execute("""
                    INSERT INTO loans (
                        borrower_id, principal, interest_rate, interest_amount,
                        total_repayable, balance_remaining,
                        loan_start_date, due_date, created_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, borrower_id, db_num(principal), db_num(interest_rate), db_num(interest_amount),
                    db_num(total_repayable), db_num(total_repayable),
                    loan_start_date, due_date, user_id)

                if not borrower_id or not new_loan_id:
                    raise RuntimeError("The database did not return the new record's id.")

                db.execute("""
                    INSERT INTO transactions (
                        transaction_type, amount, description, reference_id, reference_table, created_by
                    ) VALUES ('loan_disbursement', %s, %s, %s, 'loans', %s)
                """,
                    db_num(principal),
                    f"Loan of ₦{principal:,.2f} disbursed to {borrower_name} at {interest_rate}% APR.",
                    new_loan_id,
                    user_id)

                db.execute(
                    "UPDATE borrowers SET total_loan = total_loan + 1 WHERE id = %s", borrower_id
                )

                if principal > STAMP_DUTY_THRESHOLD:
                    db.execute("""
                        INSERT INTO fees (loan_id, fee_type, amount, payer_type, payer_id,
                                          is_refunded, refund_date)
                        VALUES (%s, 'stamp duty', %s, 'borrower', %s, FALSE, NULL)
                    """, new_loan_id, db_num(STAMP_DUTY_AMOUNT), borrower_id)

            flash(f"Loan disbursed successfully for {borrower_name}.", "success")
            return redirect(url_for('loans.view_loans'))

        except UserError as e:
            flash(str(e), "error")
            return redirect(url_for('loans.add_loan'))
        except Exception as e:
            current_app.logger.exception("add_loan failed")
            flash(f"Database error: {str(e)}", "error")
            return redirect(url_for('loans.add_loan'))

    # GET REQUEST
    try:
        historical_borrowers_list = db.execute(
            "SELECT id, full_name, phone, address, occupation FROM borrowers ORDER BY full_name ASC"
        )
    except Exception:
        historical_borrowers_list = []

    return render_template('add_loan.html', active_page='loans', existing_borrowers=historical_borrowers_list)


# ═════════════════════════════════════════════════════════════════════════════
# Repayment
# ═════════════════════════════════════════════════════════════════════════════

@loans_bp.route('/loans/<int:loan_id>/repayment', methods=['GET', 'POST'])
@admin_required
def record_repayment(loan_id):
    db = get_db()

    if request.method == 'POST':
        try:
            payment = parse_amount(request.form.get('payment_amount'), "Payment amount")
            payment_method = request.form.get('payment_method', 'Bank Transfer')
            notes = request.form.get('notes', '').strip()
            user_id = session.get('user_id')

            with transaction(db):
                # Lock the loan so two payments can't be applied to the same balance.
                res_loan = db.execute("""
                    SELECT l.id, l.total_repayable, l.amount_paid, l.due_date,
                           b.full_name AS borrower_name
                    FROM loans l
                    JOIN borrowers b ON l.borrower_id = b.id
                    WHERE l.id = %s
                    FOR UPDATE OF l
                """, loan_id)

                if not res_loan:
                    raise UserError("Loan record not found.", 'loans.view_loans')
                loan = res_loan[0]

                total_repayable = to_money(loan['total_repayable'])
                amount_paid = to_money(loan['amount_paid'])

                if resolve_loan_status(amount_paid, total_repayable, loan['due_date']) == 'completed':
                    raise UserError("This loan is already fully repaid.", 'loans.view_loans')

                # The full payment is accepted. Anything above what's owed is
                # recorded as an overpayment (tip, penalty or overdue charge).
                new_amount_paid = amount_paid + payment
                overpayment = max(Decimal('0'), new_amount_paid - total_repayable)
                new_balance = max(Decimal('0'), total_repayable - new_amount_paid)
                new_status = resolve_loan_status(new_amount_paid, total_repayable, loan['due_date'])

                db.execute("""
                    UPDATE loans
                    SET amount_paid = %s, balance_remaining = %s, status = %s
                    WHERE id = %s
                """, db_num(new_amount_paid), db_num(new_balance), new_status, loan_id)

                extra_note = (
                    f" Includes ₦{overpayment:,.2f} above total repayable (tip/penalty/overdue charge)."
                    if overpayment > 0 else ""
                )

                db.execute("""
                    INSERT INTO transactions (
                        transaction_type, amount, description,
                        reference_id, reference_table, created_by
                    ) VALUES ('repayment', %s, %s, %s, 'loans', %s)
                """,
                    db_num(payment),
                    (f"Repayment of ₦{payment:,.2f} on loan #{loan_id:04d} "
                     f"by {loan['borrower_name']} via {payment_method}. "
                     f"Balance: ₦{new_balance:,.2f}. Status → {new_status}."
                     + extra_note
                     + (f" Note: {notes}" if notes else "")),
                    loan_id,
                    user_id)

            status_msg = " Loan marked as completed!" if new_status == 'completed' else ""
            overpay_msg = f" ₦{overpayment:,.2f} recorded as extra payment." if overpayment > 0 else ""
            flash(
                f"Repayment of ₦{payment:,.2f} recorded for {loan['borrower_name']}.{status_msg}{overpay_msg}",
                "success"
            )
            return redirect(url_for('loans.view_loans'))

        except UserError as e:
            flash(str(e), "error")
            if e.endpoint:
                return redirect(url_for(e.endpoint))
            return redirect(url_for('loans.record_repayment', loan_id=loan_id))
        except Exception as e:
            current_app.logger.exception("record_repayment failed")
            flash(f"Database error: {str(e)}", "error")
            return redirect(url_for('loans.record_repayment', loan_id=loan_id))

    # --- GET request ---
    sync_loan_statuses(db)

    res_loan = db.execute("""
        SELECT
            l.id, l.principal, l.total_repayable, l.amount_paid,
            l.balance_remaining, l.due_date, l.status,
            b.full_name as borrower_name, b.occupation, b.phone,
            l.loan_start_date, l.interest_rate, l.borrower_id
        FROM loans l
        JOIN borrowers b ON l.borrower_id = b.id
        WHERE l.id = %s
    """, loan_id)

    loan = res_loan[0] if res_loan else None

    if not loan:
        flash("Loan record not found.", "error")
        return redirect(url_for('loans.view_loans'))

    repayment_history = db.execute("""
        SELECT amount, created_at, description
        FROM transactions
        WHERE reference_id = %s
          AND reference_table = 'loans'
          AND transaction_type = 'repayment'
        ORDER BY created_at DESC
    """, loan_id)

    return render_template('record_repayment.html', loan=loan, repayment_history=repayment_history)


# ═════════════════════════════════════════════════════════════════════════════
# Rollover
# ═════════════════════════════════════════════════════════════════════════════

@loans_bp.route('/loans/<int:loan_id>/rollover', methods=['POST'])
@admin_required
def roll_over_loan(loan_id):
    db = get_db()

    try:
        user_id = session.get('user_id')

        with transaction(db):
            res_loan = db.execute("""
                SELECT id, interest_rate, total_repayable, amount_paid, due_date
                FROM loans
                WHERE id = %s
                FOR UPDATE
            """, loan_id)

            if not res_loan:
                raise UserError("Loan not found.", 'loans.view_loans')
            loan = res_loan[0]

            total_repayable = to_money(loan['total_repayable'])
            amount_paid = to_money(loan['amount_paid'])
            interest_rate = Decimal(str(loan['interest_rate']))

            if resolve_loan_status(amount_paid, total_repayable, loan['due_date']) == 'completed':
                raise UserError("A completed loan cannot be rolled over.")

            # Everything still owed, unpaid principal and unpaid interest alike.
            amount_rolled = (total_repayable - amount_paid).quantize(MONEY, rounding=ROUND_HALF_UP)
            if amount_rolled <= 0:
                raise UserError("There is no outstanding balance to roll over.")
            if interest_rate < 0:
                raise UserError("Invalid loan interest rate.")

            new_interest = (amount_rolled * interest_rate / Decimal('100')).quantize(MONEY, rounding=ROUND_HALF_UP)
            new_repayable = (amount_rolled + new_interest).quantize(MONEY, rounding=ROUND_HALF_UP)

            roll_num = db.execute("""
                SELECT COALESCE(MAX(roll_num), 0) + 1 AS next_roll
                FROM roll_over WHERE loan_id = %s
            """, loan_id)[0]['next_roll']

            rollover_date = date.today()
            new_due_date = rollover_date + timedelta(days=LOAN_TERM_DAYS)

            db.execute("""
                INSERT INTO roll_over (
                    loan_id, roll_num, amount_paid, amount_rolled,
                    interest_rate, new_interest, new_repayable, rollover_date
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, loan_id, roll_num, db_num(amount_paid), db_num(amount_rolled),
                db_num(interest_rate), db_num(new_interest), db_num(new_repayable), rollover_date)

            db.execute("""
                UPDATE loans
                SET principal = %s,
                    interest_amount = %s,
                    total_repayable = %s,
                    amount_paid = 0,
                    balance_remaining = %s,
                    loan_start_date = %s,
                    due_date = %s,
                    status = 'active'
                WHERE id = %s
            """, db_num(amount_rolled), db_num(new_interest), db_num(new_repayable),
                db_num(new_repayable), rollover_date, new_due_date, loan_id)

            db.execute("""
                INSERT INTO transactions (
                    transaction_type, amount, description,
                    reference_id, reference_table, created_by
                ) VALUES ('rollover', %s, %s, %s, 'loans', %s)
            """,
                db_num(amount_rolled),
                (f"Loan rollover #{roll_num}. "
                 f"Outstanding balance rolled over: ₦{amount_rolled:,.2f}. "
                 f"New interest: ₦{new_interest:,.2f}."),
                loan_id,
                user_id)

        flash(
            f"Loan successfully rolled over! "
            f"Rollover #{roll_num}. "
            f"New repayable amount: ₦{new_repayable:,.2f}. "
            f"New due date: {new_due_date.strftime('%d %b %Y')}.",
            "success"
        )
        return redirect(url_for('loans.record_repayment', loan_id=loan_id))

    except UserError as e:
        flash(str(e), "error")
        if e.endpoint:
            return redirect(url_for(e.endpoint))
        return redirect(url_for('loans.record_repayment', loan_id=loan_id))
    except Exception as e:
        current_app.logger.exception("roll_over_loan failed")
        flash(f"Rollover failed: {str(e)}", "error")
        return redirect(url_for('loans.record_repayment', loan_id=loan_id))
