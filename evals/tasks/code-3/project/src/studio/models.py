from dataclasses import dataclass, field


@dataclass
class Plan:
    name: str
    monthly_price: float


@dataclass
class Member:
    id: str
    name: str
    email: str
    phone: str
    plan: str
    code: str | None = None  # a discount code the member holds, if any


@dataclass
class Invoice:
    id: str
    member_id: str
    month: str  # YYYY-MM
    lines: list[tuple[str, float]] = field(default_factory=list)

    def total(self) -> float:
        return round(sum(amount for _, amount in self.lines), 2)
