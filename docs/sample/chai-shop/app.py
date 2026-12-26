from shop.billing import bill
from shop.cart import add
from shop.offers import happy_hour
from shop.report import daily_report
from shop.cart import total

def main():
    cart = add(add({}, "masala chai", 2), "samosa", 3)
    print(bill(cart))
    print("To pay:", happy_hour(cart, 17))
    print("Before offers:", total(cart))
    print(daily_report(cart))

if __name__ == "__main__":
    main()
