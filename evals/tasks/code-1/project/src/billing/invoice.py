from dataclasses import dataclass, field


@dataclass
class Invoice:
    id: str
    customer_id: str
    lines: list[tuple[str, float]] = field(default_factory=list)

    def total(self) -> float:
        return round(sum(price for _, price in self.lines), 2)
