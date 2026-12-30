"""Zero-dependency holiday calendar & warm Gemi greetings (solar + major Chinese festivals 2025-2028)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Dict, Optional


@dataclass(frozen=True)
class HolidayInfo:
    name: str
    greeting: str
    major: bool = False  # major festivals highlighted in rose; lighter ones in amber


# Fixed solar holidays: (month, day) -> HolidayInfo
_SOLAR_HOLIDAYS: Dict[tuple[int, int], HolidayInfo] = {
    (1, 1): HolidayInfo("元旦", "新年快乐呀！新的一年一起加油～", major=True),
    (2, 14): HolidayInfo("情人节", "情人节快乐，记得给自己也买杯好喝的～", major=False),
    (3, 8): HolidayInfo("妇女节", "三八节快乐！愿你自由闪耀～", major=False),
    (3, 12): HolidayInfo("植树节", "植树节快乐，今天也给代码“种种树”吧～", major=False),
    (4, 1): HolidayInfo("愚人节", "愚人节快乐，小心别被奇怪的 Bug 骗到哦！", major=False),
    (5, 1): HolidayInfo("劳动节", "五一劳动节快乐！今天好好放松一下～", major=True),
    (5, 4): HolidayInfo("青年节", "五四青年节快乐，保持好奇心与热爱！", major=False),
    (6, 1): HolidayInfo("儿童节", "六一快乐！保持一颗玩心最重要～", major=False),
    (7, 1): HolidayInfo("建党节", "七一快乐～", major=False),
    (8, 1): HolidayInfo("建军节", "八一快乐～", major=False),
    (9, 10): HolidayInfo("教师节", "教师节快乐，也感谢一直带你的老师们～", major=False),
    (10, 1): HolidayInfo("国庆", "国庆节快乐！好好享受假期吧～", major=True),
    (10, 24): HolidayInfo("1024", "程序员节快乐！愿你今天零 Bug～", major=False),
    (10, 31): HolidayInfo("万圣节", "万圣节快乐！不给糖就给你加颗小星星～", major=False),
    (12, 24): HolidayInfo("平安夜", "平安夜快乐，记得吃颗苹果平平安安～", major=False),
    (12, 25): HolidayInfo("圣诞", "圣诞快乐！Merry Christmas～", major=True),
}

# Verified Chinese lunar / solar-term festivals (2025-2028)
_LUNAR_AND_TERM_HOLIDAYS: Dict[tuple[int, int, int], HolidayInfo] = {
    # 2025
    (2025, 1, 28): HolidayInfo("除夕", "除夕快乐！祝你阖家团圆、辞旧迎新～", major=True),
    (2025, 1, 29): HolidayInfo("春节", "春节快乐！祝你新年顺顺利利、万事如意～", major=True),
    (2025, 2, 12): HolidayInfo("元宵", "元宵节快乐！别忘了吃碗汤圆～", major=False),
    (2025, 4, 4): HolidayInfo("清明", "清明时节，外出记得注意天气哦～", major=True),
    (2025, 5, 31): HolidayInfo("端午", "端午安康！记得吃颗香喷喷的粽子～", major=True),
    (2025, 8, 29): HolidayInfo("七夕", "七夕快乐，愿星河与好运都偏向你～", major=False),
    (2025, 10, 6): HolidayInfo("中秋", "中秋快乐！今晚记得抬头看看月亮，吃块月饼～", major=True),
    (2025, 10, 29): HolidayInfo("重阳", "重阳安康！多陪陪家里长辈呀～", major=False),
    (2025, 12, 21): HolidayInfo("冬至", "冬至快乐！记得吃饺子或汤圆暖暖身子～", major=False),
    # 2026
    (2026, 2, 16): HolidayInfo("除夕", "除夕快乐！祝你阖家团圆、辞旧迎新～", major=True),
    (2026, 2, 17): HolidayInfo("春节", "春节快乐！马年大吉，万事顺遂～", major=True),
    (2026, 3, 3): HolidayInfo("元宵", "元宵节快乐！别忘了吃碗汤圆～", major=False),
    (2026, 4, 5): HolidayInfo("清明", "清明时节，外出记得注意天气哦～", major=True),
    (2026, 6, 19): HolidayInfo("端午", "端午安康！记得吃颗香喷喷的粽子～", major=True),
    (2026, 8, 19): HolidayInfo("七夕", "七夕快乐，愿星河与好运都偏向你～", major=False),
    (2026, 9, 25): HolidayInfo("中秋", "中秋快乐！今晚记得抬头看看月亮，吃块月饼～", major=True),
    (2026, 10, 18): HolidayInfo("重阳", "重阳安康！多陪陪家里长辈呀～", major=False),
    (2026, 12, 22): HolidayInfo("冬至", "冬至快乐！记得吃饺子或汤圆暖暖身子～", major=False),
    # 2027
    (2027, 2, 5): HolidayInfo("除夕", "除夕快乐！祝你阖家团圆、辞旧迎新～", major=True),
    (2027, 2, 6): HolidayInfo("春节", "春节快乐！羊年大吉，万事顺遂～", major=True),
    (2027, 2, 20): HolidayInfo("元宵", "元宵节快乐！别忘了吃碗汤圆～", major=False),
    (2027, 4, 5): HolidayInfo("清明", "清明时节，外出记得注意天气哦～", major=True),
    (2027, 6, 9): HolidayInfo("端午", "端午安康！记得吃颗香喷喷的粽子～", major=True),
    (2027, 8, 8): HolidayInfo("七夕", "七夕快乐，愿星河与好运都偏向你～", major=False),
    (2027, 9, 15): HolidayInfo("中秋", "中秋快乐！今晚记得抬头看看月亮，吃块月饼～", major=True),
    (2027, 10, 8): HolidayInfo("重阳", "重阳安康！多陪陪家里长辈呀～", major=False),
    (2027, 12, 22): HolidayInfo("冬至", "冬至快乐！记得吃饺子或汤圆暖暖身子～", major=False),
    # 2028
    (2028, 1, 25): HolidayInfo("除夕", "除夕快乐！祝你阖家团圆、辞旧迎新～", major=True),
    (2028, 1, 26): HolidayInfo("春节", "春节快乐！猴年大吉，灵气满满～", major=True),
    (2028, 2, 9): HolidayInfo("元宵", "元宵节快乐！别忘了吃碗汤圆～", major=False),
    (2028, 4, 4): HolidayInfo("清明", "清明时节，外出记得注意天气哦～", major=True),
    (2028, 5, 28): HolidayInfo("端午", "端午安康！记得吃颗香喷喷的粽子～", major=True),
    (2028, 8, 26): HolidayInfo("七夕", "七夕快乐，愿星河与好运都偏向你～", major=False),
    (2028, 10, 3): HolidayInfo("中秋", "中秋快乐！今晚记得抬头看看月亮，吃块月饼～", major=True),
    (2028, 10, 26): HolidayInfo("重阳", "重阳安康！多陪陪家里长辈呀～", major=False),
    (2028, 12, 21): HolidayInfo("冬至", "冬至快乐！记得吃饺子或汤圆暖暖身子～", major=False),
}


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-based) weekday (Mon=0..Sun=6) of the given month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def get_holiday(day: date) -> Optional[HolidayInfo]:
    """Return the HolidayInfo for `day`, prioritizing traditional/major festivals."""
    hit = _LUNAR_AND_TERM_HOLIDAYS.get((day.year, day.month, day.day))
    if hit is not None:
        return hit
    solar = _SOLAR_HOLIDAYS.get((day.month, day.day))
    if solar is not None:
        return solar
    if day.month == 5 and day == _nth_weekday(day.year, 5, 6, 2):
        return HolidayInfo("母亲节", "母亲节快乐，记得给妈妈发条消息呀～", major=False)
    if day.month == 6 and day == _nth_weekday(day.year, 6, 6, 3):
        return HolidayInfo("父亲节", "父亲节快乐，记得给爸爸问个好呀～", major=False)
    if day.month == 11 and day == _nth_weekday(day.year, 11, 3, 4):
        return HolidayInfo("感恩节", "感恩节快乐，谢谢一直陪伴 Gemi 的你～", major=False)
    return None
