from shop.cart import total
from shop.menu import is_drink


def happy_hour(cart, hour):
    amount = total(cart)
    drinks = [item for item in cart if is_drink(item)]
    spare = len(cart)
    if 16 <= hour < 18 and drinks:
        return amount - amount // 10
    return amount


def old_diwali_offer(cart):
    return total(cart) - 21
