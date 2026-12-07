from datetime import datetime, timezone

from noticias_reuters import links_do_dia


def test_links_do_dia_fica_com_hoje_e_ontem():
    agora = datetime(2026, 12, 7, 15, tzinfo=timezone.utc)
    urls = [
        "https://www.reuters.com/world/us/fed-holds-2026-12-07/?utm=a",
        "https://www.reuters.com/world/us/fed-holds-2026-12-07/",
        "https://www.reuters.com/business/old-2026-12-04/",
        "https://www.reuters.com/business/yesterday-2026-12-06/",
        "https://www.reuters.com/markets/",
        "https://example.com/x-2026-12-07/",
    ]
    assert links_do_dia(urls, agora) == [
        "https://www.reuters.com/world/us/fed-holds-2026-12-07/",
        "https://www.reuters.com/business/yesterday-2026-12-06/",
    ]


if __name__ == "__main__":
    test_links_do_dia_fica_com_hoje_e_ontem()
    print("ok")
