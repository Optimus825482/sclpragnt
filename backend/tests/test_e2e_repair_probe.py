from app.e2e_repair_probe import add


def test_add_returns_sum():
    assert add(2, 3) == 5
