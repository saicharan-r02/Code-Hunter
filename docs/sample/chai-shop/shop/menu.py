PRICES = {
    "masala chai": 20,
    "ginger chai": 25,
    "filter coffee": 30,
    "lemon tea": 18,
    "samosa": 15,
    "bun maska": 35,
}


def price_of(item):
    return PRICES.get(item, 0)


def is_drink(item):
    return item.endswith(("chai", "coffee", "tea"))
