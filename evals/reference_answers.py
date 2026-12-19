"""Independent oracle for eval expected values. Written directly from /specs, NOT from the pipeline.
Usage: python evals/reference_answers.py data/cloudnova_invoices.csv  (or call answers(path))"""
import re, sys, json
import pandas as pd

PLAN = {'starter': 'starter', 'start': 'starter', 'tier 1': 'starter', 'pro': 'pro', 'professional': 'pro',
        'tier 2': 'pro', 'enterprise': 'enterprise', 'ent': 'enterprise', 'tier 3': 'enterprise'}
CYCLE = {'monthly': 'monthly', 'annual': 'annual', 'annually': 'annual', 'yearly': 'annual'}
STATUS = {**dict.fromkeys(['paid', 'complete', 'completed', 'success'], 'paid'),
          **dict.fromkeys(['pending', 'in_review', 'awaiting'], 'pending'),
          **dict.fromkeys(['failed', 'declined', 'error'], 'failed'),
          **dict.fromkeys(['refunded', 'refund', 'charged_back'], 'refunded'),
          **dict.fromkeys(['void', 'cancelled', 'canceled'], 'void')}
PRECEDENCE = ['refunded', 'void', 'paid', 'failed', 'pending']  # first wins on conflict
BOOL = {'true': True, 'yes': True, '1': True, 'y': True, 'false': False, 'no': False, '0': False, 'n': False}
LIST_PRICE = {'starter': 49, 'pro': 99, 'enterprise': 299}
FX = {'USD': 1.0, 'EUR': 1.08, 'GBP': 1.27}


def parse_date(s):
    s = s.strip()
    if re.fullmatch(r'\d{4}-\d{2}-\d{2}', s): return pd.to_datetime(s, format='%Y-%m-%d')
    if re.fullmatch(r'\d{4}/\d{2}/\d{2}', s): return pd.to_datetime(s, format='%Y/%m/%d')
    if re.fullmatch(r'\d{2}/\d{2}/\d{4}', s): return pd.to_datetime(s, format='%m/%d/%Y')
    if re.fullmatch(r'\d{2}-\d{2}-\d{4}', s): return pd.to_datetime(s, format='%d-%m-%Y')
    return pd.to_datetime(s, format='%b %d %Y')


def clean(path):
    df = pd.read_csv(path, dtype=str, keep_default_na=False).drop_duplicates()
    df['plan'] = df.plan.str.strip().str.lower().map(PLAN)
    df['billing_cycle'] = df.billing_cycle.str.strip().str.lower().map(CYCLE)
    df['status'] = df.status.str.strip().str.lower().map(STATUS)
    df['churned'] = df.churned.str.strip().str.lower().map(BOOL)
    df['seats'] = df.seats.astype(int)
    df['discount_pct'] = df.discount_pct.astype(float)
    df['csat_score'] = pd.to_numeric(df.csat_score, errors='coerce')
    df['invoice_date'] = df.invoice_date.map(parse_date)
    amt = df.amount.str.replace(r'[^\d.\-]', '', regex=True).astype(float).abs()
    df['amount_local'] = amt.where(df.status != 'refunded', -amt)          # sign follows status
    df['amount_usd'] = (df.amount_local / df.currency.map(FX)).round(2)    # see SPEC FX open question
    # near-dup resolution: status precedence
    df['rank'] = df.status.map(PRECEDENCE.index)
    df = df.sort_values(['invoice_id', 'rank']).drop_duplicates('invoice_id')
    df['mrr_usd'] = df.plan.map(LIST_PRICE) * df.seats * (1 - df.discount_pct / 100)
    return df


def accounts(df):
    latest = df.sort_values(['invoice_date', 'invoice_id']).groupby('account_id').tail(1)
    return latest.set_index('account_id')[['plan', 'region', 'churned', 'mrr_usd', 'csat_score']]


def answers(path):
    df = clean(path)
    acc = accounts(df)
    rev = df[df.status.isin(['paid', 'refunded'])]
    out = {}
    out['Q1_recognized_revenue_2024_usd'] = round(rev[rev.invoice_date.dt.year == 2024].amount_usd.sum(), 2)
    out['Q1b_paid_only_gross_2024_usd'] = round(df[(df.status == 'paid') & (df.invoice_date.dt.year == 2024)].amount_usd.sum(), 2)
    active = acc[~acc.churned]
    out['Q2_avg_mrr_per_active_account_by_region'] = active.groupby('region').mrr_usd.mean().round(2).sort_values(ascending=False).to_dict()
    out['Q2b_avg_mrr_all_accounts_by_region'] = acc.groupby('region').mrr_usd.mean().round(2).sort_values(ascending=False).to_dict()
    ref = df[df.status == 'refunded']
    out['Q3_refunds_usd'] = round(ref.amount_usd.sum(), 2)
    out['Q3_refund_count'] = int(len(ref))
    out['Q4_churn_rate_by_plan'] = acc.groupby('plan').churned.mean().round(4).to_dict()
    by_acc = rev.groupby('account_id').amount_usd.sum().sort_values(ascending=False).head(5).round(2)
    out['Q5_top5_by_account_id'] = [{'account_id': a, 'revenue_usd': v, 'csat': acc.csat_score.get(a), 'flag_csat_le_2': None if pd.isna(acc.csat_score.get(a)) else bool(acc.csat_score.get(a) <= 2)} for a, v in by_acc.items()]
    out['Q5b_top5_by_account_name'] = rev.groupby('account_name').amount_usd.sum().sort_values(ascending=False).head(5).round(2).to_dict()
    stuck = df[df.status.isin(['pending', 'failed'])]
    out['Q6_stuck_count'] = stuck.status.value_counts().to_dict()
    out['Q6_exposed_usd'] = round(stuck.amount_usd.sum(), 2)
    out['_rows_after_cleaning'] = int(len(df))
    return out


def main(path):
    print(json.dumps(answers(path), indent=2, default=str))


if __name__ == '__main__':
    main(sys.argv[1])
