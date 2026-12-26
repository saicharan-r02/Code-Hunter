import os
from shop.menu import price_of


def daily_report(cart):
    rows = []
    sold = 0
    for item, quantity in sorted(cart.items()):
        cost = price_of(item) * quantity
        if cost <= 0:
            continue
        sold += cost
        rows.append(f"{item} x {quantity} = {cost}")
    rows.append(f"Sold today: {sold}")
    return "\n".join(rows)
