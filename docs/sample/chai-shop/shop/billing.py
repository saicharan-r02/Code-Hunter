import json
from shop.menu import price_of


def bill(cart):
    lines = []
    total = 0
    for item, quantity in sorted(cart.items()):
        cost = price_of(item) * quantity
        if cost <= 0:
            continue
        total += cost
        lines.append(f"{item} x {quantity} = {cost}")
    lines.append(f"Total: {total}")
    return "\n".join(lines)
