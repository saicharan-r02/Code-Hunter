from shop.menu import price_of


def add(cart, item, quantity=1):
    cart[item] = cart.get(item, 0) + quantity
    return cart


def remove(cart, item):
    cart.pop(item, None)
    return cart


def total(cart):
    amount = 0
    for item, quantity in cart.items():
        amount += price_of(item) * quantity
    return amount
