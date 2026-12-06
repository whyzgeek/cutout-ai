from src.studio.models import Invoice, Member


def revenue_by_plan(invoices: list[Invoice], members: dict[str, Member]) -> dict[str, float]:
    totals: dict[str, float] = {}
    for invoice in invoices:
        plan = members[invoice.member_id].plan
        totals[plan] = round(totals.get(plan, 0.0) + invoice.total(), 2)
    return totals
