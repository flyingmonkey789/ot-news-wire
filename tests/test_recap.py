from datetime import date

from pipeline.recap import label_long, label_short, share_chart, week_start


def test_week_starts_on_friday():
    assert week_start(date(2026, 12, 24)) == date(2026, 12, 18)   # Thursday
    assert week_start(date(2026, 12, 18)) == date(2026, 12, 18)   # Friday
    assert week_start(date(2026, 12, 20)) == date(2026, 12, 18)   # Sunday


def test_labels():
    assert label_long(date(2026, 12, 18)) == "December 18–24, 2026"
    assert label_short(date(2026, 11, 27)) == "Nov 27 – Dec 3, 2026"
    assert label_long(date(2026, 12, 25)) == "December 25–31, 2026"
    assert label_long(date(2027, 12, 31)) == "December 31, 2027 – January 6, 2028"


def test_share_chart_percentages():
    stories = [{"category": "Incidents"}] * 3 + [{"category": "Policy"}]
    html = share_chart(stories)
    assert "75%" in html and "25%" in html and html.index("Incidents") < html.index("Policy")
