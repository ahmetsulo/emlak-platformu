def calculate_property_score(
    price: float,
    net_sqm: int,
    neighborhood_avg_sqm: float | None,
    estimated_monthly_rent: float | None
) -> dict:
    unit_sqm_price = round(price / net_sqm, 2)
    score_label = "Veri Yetersiz"
    diff_percent = 0.0
    badge_color = "gray"

    if neighborhood_avg_sqm and neighborhood_avg_sqm > 0:
        diff_percent = round(((unit_sqm_price - neighborhood_avg_sqm) / neighborhood_avg_sqm) * 100, 1)
        
        if diff_percent <= -10:
            score_label = f"Fırsat İlan (Ortalamanın %{abs(diff_percent)} Altında)"
            badge_color = "green"
        elif -10 < diff_percent <= 5:
            score_label = "Piyasa Değerinde"
            badge_color = "blue"
        else:
            score_label = f"Ortalamanın %{diff_percent} Üzerinde"
            badge_color = "orange"

    amortization_years = None
    if estimated_monthly_rent and estimated_monthly_rent > 0:
        annual_rent = estimated_monthly_rent * 12
        amortization_years = round(price / annual_rent, 1)

    return {
        "unit_sqm_price": unit_sqm_price,
        "diff_percent": diff_percent,
        "score_label": score_label,
        "badge_color": badge_color,
        "amortization_years": amortization_years
    }