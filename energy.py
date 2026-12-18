"""根据档案估算维持体重时的日均能量消耗，单位为千卡/天。"""

ENERGY_URL = ("https://www.canada.ca/en/health-canada/services/food-nutrition/"
              "healthy-eating/dietary-reference-intakes/tables/equations-estimate-energy-requirement.html")
# 加拿大卫生部 EER 成人公式。系数依次乘以常量、周岁、身高（厘米）、体重（公斤）。
EQUATIONS = {
    "male": {
        "inactive": (753.07, -10.83, 6.50, 14.10),
        "low": (581.47, -10.83, 8.30, 14.94),
        "active": (1004.82, -10.83, 6.52, 15.91),
        "very": (-517.88, -10.83, 15.61, 19.11),
    },
    "female": {
        "inactive": (584.90, -7.01, 5.72, 11.71),
        "low": (575.77, -7.01, 6.60, 12.14),
        "active": (710.25, -7.01, 6.54, 12.34),
        "very": (511.83, -7.01, 9.07, 12.56),
    },
}
ACTIVITY = {"inactive": "很少活动", "low": "轻度活动", "active": "活跃", "very": "非常活跃"}
SEX = {"male": "男", "female": "女"}


def age_group(age):
    """按周岁分类，未填写和零岁分开处理。"""
    if age is None:
        return "年龄未填"
    for limit, label in [(2, "婴幼儿"), (6, "学龄前儿童"), (18, "学龄儿童与青少年"),
                         (65, "成年人"), (80, "老年人")]:
        if age < limit:
            return label
    return "高龄老年人"


def daily_energy(profile):
    """只使用已填写的档案，不猜活动量，也不重复累加步行能耗。"""
    age = profile.get("age")
    if age is not None and age < 19:
        return None, "未满 19 岁，暂不使用成人能量公式"
    if profile.get("special"):
        return None, "孕期或哺乳期需单独评估能量需求"
    fields = {"age":"年龄", "sex":"性别", "height":"身高", "weight":"体重", "activity":"日常活动量"}
    missing = [label for key, label in fields.items() if profile.get(key) is None]
    if missing:
        return None, "请在档案中补充" + "、".join(missing)
    base, years, cm, kg = EQUATIONS[profile["sex"]][profile["activity"]]
    value = round(base + years * age + cm * profile["height"] + kg * profile["weight"])
    if value <= 0:
        return None, "请检查年龄、身高和体重"
    return value, "体重稳定时的日均估算，已含日常活动，非当天实测值"


def dashboard(user):
    """聊天与主页使用同一组分类和计算规则。"""
    kcal, note = daily_energy(user)
    return {**user, "special": bool(user["special"]), "group": age_group(user["age"]),
            "energy": {"kcal": kcal, "note": note, "url": ENERGY_URL}}
