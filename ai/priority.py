# ==========================================
# FixNear AI - Priority Prediction
# ==========================================

def predict_priority(category, description):

    category = category.lower()
    description = description.lower()

    # HIGH PRIORITY
    high_keywords = [
        "accident",
        "danger",
        "dangerous",
        "fire",
        "flood",
        "overflow",
        "blocked road",
        "major leak",
        "electric shock",
        "sparking",
        "broken signal",
        "severe",
        "emergency"
    ]

    for keyword in high_keywords:
        if keyword in description:
            return "High"

    high_categories = [
        "traffic",
        "water_leakage"
    ]

    if category in high_categories:
        return "High"

    # MEDIUM PRIORITY
    medium_categories = [
        "pothole",
        "drainage",
        "streetlight"
    ]

    if category in medium_categories:
        return "Medium"

    # LOW PRIORITY
    low_categories = [
        "garbage",
        "other"
    ]

    if category in low_categories:
        return "Low"

    # DEFAULT
    return "Medium"


# ==========================================
# TEST
# ==========================================

if __name__ == "__main__":

    test_cases = [
        ("pothole", "Large pothole causing danger"),
        ("water_leakage", "Water leaking onto road"),
        ("garbage", "Small garbage pile"),
        ("streetlight", "Streetlight not working"),
        ("traffic", "Broken traffic signal")
    ]

    print("========================================")
    print("FixNear AI Priority Prediction")
    print("========================================")

    for category, description in test_cases:

        priority = predict_priority(
            category,
            description
        )

        print(
            f"{category} → {priority}"
        )

    print("========================================")