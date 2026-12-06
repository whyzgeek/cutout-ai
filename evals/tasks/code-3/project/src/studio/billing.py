from src.studio.models import Invoice, Member, Plan


def monthly_invoices(members: dict[str, Member], plans: dict[str, Plan], month: str) -> list[Invoice]:
    """One invoice per member for the month: their plan's price."""
    invoices = []
    for member in members.values():
        plan = plans[member.plan]
        lines = [(f"{plan.name} membership", plan.monthly_price)]
        invoices.append(Invoice(f"{month}-{member.id}", member.id, month, lines))
    return invoices
