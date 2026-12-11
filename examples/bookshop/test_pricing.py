from pricing import Customer, Line, cart_total


def test_member_discount():
    assert cart_total([Line("a", 1000, 1)], Customer("m", is_member=True)) == 900


def test_bulk_beats_member_no_stacking():
    lines = [Line("a", 100, 6), Line("b", 100, 4)]
    assert cart_total(lines, Customer("m", is_member=True)) == 850


def test_rounds_down():
    assert cart_total([Line("a", 999, 1)], Customer("m", is_member=True)) == 899
