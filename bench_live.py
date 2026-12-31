#!/usr/bin/env python3
"""Live streaming ASR benchmark: accuracy (raw & normalized), latency, and stability.

Usage:
    python bench_live.py MANIFEST.json [--engine auto] [--model M] [--vad auto] [--pace 0|1] [--json]
        [--partial-full-s S] [--continuous] [--decode-ranges]

Reads the same manifest row format as ``bench_wer_cer.py --manifest``. Joins rows
of each (language, device, noise, model) group with 1 s of low noise into one
stream and runs a live session. Never prints or logs a reference, hypothesis, or
file name.

A final is never a first partial. `partial_coverage` counts the utterances that showed
no partial, so read `without_partial` beside each first-partial latency. `decode_audio`
counts the audio that the session asked the engine to decode.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import difflib
import hashlib
import inspect
import json
import math
from pathlib import Path
import random
import re
import struct
import sys
import threading
import time
from typing import Any, Callable, Sequence
import unicodedata

from bench_wer_cer import (
    TOKENIZER_VERSION,
    ErrorRateResult,
    _max_rss_kib,
    align_edit_ops,
    entity_hits,
    normalize_chinese_chars,
    normalize_english_words,
    normalize_mixed_tokens,
)
from local_voice import InvalidAudioError, SAMPLE_RATE, iter_wav_pcm
from local_voice_runtime.contracts import (
    Commit,
    End,
    Event,
    LiveOptions,
    Partial,
    Problem,
    join_transcript,
)

NORMALIZER = "1"

_FRAME_SAMPLES = 512
_FRAME_BYTES = _FRAME_SAMPLES * 2
_LOW_NOISE_RMS = 3.0  # ~ -80.8 dBFS low background noise between joined clips

# Common high-frequency Simplified/Traditional pairs for script-mismatch detection.
# Stored as explicit two-character pairs so alignment cannot drift.
# Evaluation never converts scripts; it counts mismatches transparently.
_SIMP_TRAD_PAIRS = (
    "们們 这這 为為 国國 会會 计計 时時 来來 进進 动動 现現 实實 发發 开開 关關 产產 学學 电電 车車 书書 "
    "语語 话話 说說 请請 谢謝 认認 识識 论論 记記 证證 设設 许許 评評 试試 读讀 调調 谈談 课課 谁誰 误誤 "
    "诺諾 谋謀 谓謂 谨謹 谱譜 贝貝 负負 贡貢 财財 责責 贤賢 败敗 货貨 质質 购購 贫貧 贴貼 贵貴 贷貸 贸貿 "
    "费費 贺賀 资資 赋賦 赏賞 赔賠 赖賴 赚賺 赛賽 赞贊 赠贈 赢贏 见見 观觀 规規 视視 览覽 觉覺 亲親 轨軌 "
    "军軍 软軟 较較 载載 轻輕 辉輝 辈輩 轮輪 辑輯 输輸 转轉 达達 运運 还還 远遠 违違 连連 迟遲 迹跡 适適 "
    "选選 递遞 遗遺 遥遙 邓鄧 郑鄭 邻鄰 邮郵 门門 闪閃 闭閉 问問 闲閒 间間 闷悶 闹鬧 闻聞 阅閱 阔闊 队隊 "
    "阳陽 阴陰 阵陣 阶階 际際 陆陸 陈陳 险險 随隨 隐隱 难難 离離 虽雖 双雙 鸡雞 杂雜 静靜 韦韋 韧韌 韩韓 "
    "页頁 顶頂 项項 顺順 须須 顽頑 顾顧 顿頓 预預 领領 颇頗 颈頸 频頻 颗顆 题題 额額 颜顏 愿願 颠顛 类類 "
    "风風 飘飄 飞飛 饭飯 饮飲 饰飾 饱飽 饼餅 馆館 饶饒 饿餓 马馬 驱驅 驳駁 驶駛 驻駐 驾駕 骂罵 验驗 骑騎 "
    "骗騙 骚騷 骤驟 鱼魚 鲁魯 鲜鮮 鸟鳥 鸣鳴 鸭鴨 鸿鴻 鹅鵝 鹰鷹 麦麥 黄黃 齐齊 齿齒 龄齡 龙龍 龟龜 东東 "
    "乐樂 买買 乱亂 争爭 亏虧 云雲 亚亞 亩畝 亿億 仅僅 从從 仑侖 仓倉 仪儀 价價 众眾 优優 伟偉 传傳 伤傷 "
    "伦倫 伪偽 体體 余餘 佣傭 侠俠 侣侶 侦偵 侧側 侨僑 俩倆 俭儉 债債 倾傾 偿償 储儲 儿兒 党黨 兰蘭 兴興 "
    "养養 兽獸 内內 冈岡 册冊 写寫 农農 冲衝 决決 况況 冻凍 净淨 准準 凉涼 减減 几幾 凤鳳 凭憑 凯凱 击擊 "
    "划劃 刘劉 则則 刚剛 创創 删刪 别別 剂劑 剑劍 剧劇 劝勸 办辦 务務 励勵 劲勁 劳勞 势勢 勋勳 汇匯 区區 "
    "医醫 华華 协協 单單 卖賣 卢盧 卫衛 却卻 厂廠 厅廳 历歷 厉厲 压壓 厌厭 厕廁 厢廂 厦廈 厨廚 县縣 参參 "
    "变變 叙敘 叠疊 台臺 叶葉 号號 叹歎 吓嚇 吗嗎 吨噸 听聽 启啟 吴吳 员員 响響 唤喚 喷噴 团團 园園 围圍 "
    "图圖 圆圓 圣聖 场場 坏壞 块塊 坚堅 坛壇 坝壩 坠墜 垒壘 垦墾 垫墊 报報 壮壯 声聲 壳殼 壶壺 处處 备備 "
    "复復 够夠 头頭 夸誇 夹夾 夺奪 奋奮 奖獎 奥奧 妆妝 妇婦 妈媽 娇嬌 娱娛 婴嬰 孙孫 宁寧 宝寶 宠寵 审審 "
    "宪憲 宫宮 宽寬 宾賓 寝寢 对對 寻尋 导導 寿壽 将將 尔爾 尘塵 尝嘗 尽盡 层層 届屆 属屬 屡屢 岁歲 岂豈 "
    "岗崗 岛島 岭嶺 岳嶽 峡峽 币幣 帅帥 师師 帐帳 帘簾 帜幟 带帶 帮幫 干幹 并並 广廣 庄莊 庆慶 库庫 应應 "
    "庙廟 庞龐 废廢 异異 弃棄 张張 弥彌 弯彎 弹彈 强強 归歸 当當 录錄 彻徹 径徑 忆憶 忧憂 怀懷 态態 总總 "
    "恋戀 恳懇 恶惡 恼惱 悬懸 惊驚 惧懼 惨慘 惩懲 惫憊 惭慚 惯慣 愤憤 懒懶 戏戲 战戰 户戶 扑撲 托託 执執 "
    "扩擴 扫掃 扬揚 扰擾 抚撫 抛拋 抢搶 护護 担擔 拟擬 拢攏 拣揀 拥擁 拦攔 拧擰 拨撥 择擇 挂掛 挚摯 挠撓 "
    "挡擋 挣掙 挤擠 挥揮 损損 摇搖 摆擺 摊攤 携攜 摄攝 攒攢 敌敵 敛斂 数數 斋齋 断斷 无無 旧舊 旷曠 昼晝 "
    "显顯 晋晉 晒曬 晓曉 晕暈 暂暫 术術 机機 杀殺 权權 条條 杨楊 杰傑 极極 构構 枪槍 枫楓 柜櫃 标標 栈棧 "
    "栋棟 栏欄 树樹 栖棲 样樣 档檔 桥橋 桩樁 梦夢 检檢 楼樓 樱櫻 欢歡 欧歐 残殘 毁毀 毕畢 毙斃 气氣 氢氫 "
    "汉漢 汤湯 沟溝 没沒 沧滄 沪滬 沥瀝 沦淪 泪淚 泽澤 洁潔 洒灑 洼窪 浅淺 浇澆 浊濁 测測 济濟 浑渾 浓濃 "
    "涂塗 涌湧 涛濤 涝澇 润潤 涧澗 涨漲 涩澀 淀澱 渊淵 渐漸 渔漁 渗滲 温溫 湾灣 湿濕 溃潰 溅濺 滞滯 满滿 "
    "滤濾 滥濫 滨濱 滩灘 潜潛 濒瀕 灭滅 灯燈 灵靈 灾災 灿燦 炉爐 炖燉 点點 炼煉 炽熾 烁爍 烂爛 烛燭 烟煙 "
    "烦煩 烧燒 烫燙 焖燜 营營 焕煥 爱愛 爷爺 墙牆 牵牽 牺犧 状狀 犹猶 独獨 狭狹 狮獅 狱獄 猎獵 猪豬 猫貓 "
    "献獻 玛瑪 环環 玺璽 琐瑣 瑶瑤 画畫 畅暢 畴疇 疗療 疯瘋 症癥 痒癢 瘫癱 皱皺 盏盞 盐鹽 监監 盖蓋 盗盜 "
    "盘盤 睁睜 着著 瞒瞞 瞩矚 矫矯 码碼 砖磚 砚硯 础礎 硕碩 确確 碱鹼 碍礙 礼禮 祷禱 祸禍 禅禪 秃禿 种種 "
    "积積 称稱 税稅 稳穩 穷窮 窃竊 窍竅 窑窯 窜竄 窝窩 窥窺 竞競 笔筆 笋筍 筑築 筛篩 筝箏 筹籌 签簽 简簡 "
    "箫簫 篮籃 篱籬 粤粵 粮糧 紧緊 纠糾 红紅 纤纖 约約 级級 纪紀 纬緯 纯純 纱紗 纲綱 纳納 纵縱 纷紛 纸紙 "
    "纹紋 纺紡 纽紐 线線 练練 组組 绅紳 细細 织織 终終 绊絆 绍紹 经經 绑綁 绒絨 结結 绕繞 绘繪 给給 绚絢 "
    "络絡 绝絕 绞絞 统統 继繼 绩績 绪緒 续續 绰綽 绳繩 维維 绵綿 绷繃 综綜 绿綠 缓緩 缔締 编編 缘緣 缝縫 "
    "缠纏 缩縮 缴繳 罚罰 罢罷 罗羅 义義 习習 翘翹 联聯 聪聰 肃肅 肠腸 肤膚 肾腎 肿腫 胀脹 胁脅 胆膽 胜勝 "
    "胶膠 脉脈 脏臟 脐臍 脑腦 脓膿 脚腳 脱脫 脸臉 腊臘 腻膩 腾騰 舍捨 舰艦 舱艙 艳豔 艺藝 节節 芦蘆 苍蒼 "
    "苏蘇 苹蘋 范範 茎莖 茧繭 荐薦 荡蕩 荣榮 药藥 获獲 莹瑩 萧蕭 萨薩 葱蔥 蒋蔣 蓝藍 虚虛 虏虜 虑慮 虫蟲 "
    "虾蝦 蚀蝕 蚁蟻 蚂螞 蚕蠶 蛮蠻 蛰蟄 蜕蛻 蜗蝸 蜡蠟 蝇蠅 蝉蟬 补補 衬襯 袄襖 袜襪 袭襲 装裝 裤褲 触觸 "
    "誉譽 誊謄 订訂 讨討 让讓 训訓 讯訊 讲講 讳諱 讶訝 讹訛 讼訟 讽諷 访訪 诀訣 诅詛 诈詐 诉訴 诊診 词詞 "
    "译譯 诗詩 诚誠 诞誕 询詢 该該 详詳 诸諸 谅諒 谊誼 谜謎 谣謠 谷穀 丰豐 竖豎 贞貞 账賬 贩販 贪貪 贬貶 "
    "贯貫 贱賤 贼賊 贿賄 赌賭 赐賜 赵趙 赶趕 趋趨 跃躍 践踐 踊踴 踪蹤 躯軀 轧軋 轩軒 轰轟 辅輔 辆輛 辞辭 "
    "辩辯 边邊 辽遼 迁遷 过過 迈邁 逊遜 逻邏 郁鬱 酝醞 酿釀 释釋 里裡 鉴鑒 针針 钉釘 钙鈣 钝鈍 钞鈔 钟鐘 "
    "钠鈉 钢鋼 钩鉤 钮鈕 钱錢 钳鉗 钻鑽 铁鐵 铃鈴 铅鉛 铜銅 铝鋁 铭銘 铬鉻 铮錚 银銀 铸鑄 铺鋪 链鏈 销銷 "
    "锁鎖 锄鋤 锅鍋 锈鏽 锋鋒 锐銳 错錯 锡錫 锦錦 键鍵 锯鋸 镇鎮 镜鏡 镀鍍 锻鍛 镍鎳 长長 闯闖 闰閏 闸閘 "
    "阀閥 阁閣 阉閹 阎閻 阐闡 隶隸 雏雛 雾霧 霁霽 霉黴 韵韻 顷頃 颁頒 颂頌 颅顱 颊頰 颤顫 飒颯 飙飆 饥飢 "
    "饲飼 饵餌 饺餃 馋饞 馈饋 馏餾 馒饅 驭馭 驮馱 驯馴 驰馳 驴驢 驼駝 骄驕 骆駱 骇駭 骏駿 骡騾 魇魘 鲤鯉 "
    "鲸鯨 鸥鷗 鸦鴉 鸯鴦 鸽鴿 鹊鵲 鹏鵬 鹤鶴 麸麩"
).split()
_SIMP_TO_TRAD: dict[str, str] = {
    pair[0]: pair[1] for pair in _SIMP_TRAD_PAIRS if len(pair) == 2
}
_TRAD_TO_SIMP: dict[str, str] = {
    pair[1]: pair[0] for pair in _SIMP_TRAD_PAIRS if len(pair) == 2
}

_EN_ONES_1_9: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
}
_EN_TEENS: dict[str, int] = {
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
}
_EN_SMALL: dict[str, int] = {
    "zero": 0,
    "oh": 0,
    **_EN_ONES_1_9,
    **_EN_TEENS,
}
_EN_TENS: dict[str, int] = {
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}
_EN_BIG_SCALES: dict[str, int] = {
    "thousand": 1000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
}
_EN_SCALES: dict[str, int] = {
    "hundred": 100,
    **_EN_BIG_SCALES,
}
_EN_YEAR_PREFIXES: dict[str, int] = {
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
}
_EN_NUM_WORDS = set(_EN_SMALL) | set(_EN_TENS) | set(_EN_SCALES)

_ZH_DIGITS: dict[str, int] = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "兩": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_ZH_UNITS: dict[str, int] = {"十": 10, "百": 100, "千": 1000}
_ZH_BIG_UNITS: dict[str, int] = {
    "万": 10_000,
    "萬": 10_000,
    "亿": 100_000_000,
    "億": 100_000_000,
}
_ZH_NUM_CHARS = set(_ZH_DIGITS) | set(_ZH_UNITS) | set(_ZH_BIG_UNITS)
# Match Chinese numerals; keep 点/點 as clock time when followed by 十/分/秒/钟/整/半/刻.
_ZH_NUM_RE = re.compile(
    r"[零〇一二两兩三四五六七八九十百千万萬亿億]+"
    r"(?:[点點][零〇一二三四五六七八九]+(?![十百千万萬亿億分秒钟鐘整半刻]))?"
)


def _parse_zh_int(token: str) -> str | None:
    """Strictly parse a Chinese integer or digit sequence, returning its canonical digit string."""
    if not token:
        return None
    # Pure digit sequence (e.g. "二零二四" -> "2024", "零零七" -> "007").
    if all(ch in _ZH_DIGITS for ch in token):
        if len(token) == 1:
            return str(_ZH_DIGITS[token])
        if "两" in token or "兩" in token:
            return None
        return "".join(str(_ZH_DIGITS[ch]) for ch in token)

    total = 0
    section = 0
    pending_digit: int | None = None
    last_unit_in_section = 10_000
    last_big_unit = 10**12
    last_emitted_unit: int | None = None
    saw_zero = False

    for ch in token:
        if ch in ("零", "〇"):
            if pending_digit is not None or saw_zero:
                return None
            saw_zero = True
            last_emitted_unit = None
        elif ch in _ZH_DIGITS:
            if pending_digit is not None:
                # Reject adjacent digits without a unit inside a structured numeral (e.g. 二十一二).
                return None
            pending_digit = _ZH_DIGITS[ch]
        elif ch in _ZH_UNITS:
            unit = _ZH_UNITS[ch]
            if unit >= last_unit_in_section:
                return None
            if pending_digit is None:
                if unit != 10 or section != 0 or saw_zero:
                    return None
                digit = 1
            else:
                digit = pending_digit
            section += digit * unit
            pending_digit = None
            last_unit_in_section = unit
            last_emitted_unit = unit
            saw_zero = False
        elif ch in _ZH_BIG_UNITS:
            big_unit = _ZH_BIG_UNITS[ch]
            if big_unit >= last_big_unit:
                return None
            if pending_digit is not None:
                section += pending_digit
                pending_digit = None
            if section == 0:
                return None
            total += section * big_unit
            section = 0
            last_unit_in_section = 10_000
            last_big_unit = big_unit
            last_emitted_unit = big_unit
            saw_zero = False
        else:
            return None

    if saw_zero and pending_digit is None:
        return None
    if pending_digit is not None:
        # Colloquial shorthand without intervening 零: 一万五 -> 15000, 两百五 -> 250, 三千二 -> 3200.
        if not saw_zero and last_emitted_unit is not None and last_emitted_unit >= 100:
            section += pending_digit * (last_emitted_unit // 10)
        else:
            section += pending_digit
    return str(total + section)


def _replace_zh_numbers(text: str) -> str:
    # Handle percentages first: 百分之五十 -> 50%, 百分之3.5 -> 3.5%
    def _pct_sub(match: re.Match[str]) -> str:
        raw = match.group(1)
        if re.fullmatch(r"\d+(?:\.\d+)?", raw):
            return f"{raw}%"
        converted = _replace_zh_number_match(raw)
        if converted == raw:
            return match.group(0)
        return f"{converted}%"

    text = re.sub(
        r"百分之([零〇一二两兩三四五六七八九十百千万萬亿億]+(?:[点點][零〇一二三四五六七八九]+)?|\d+(?:\.\d+)?)",
        _pct_sub,
        text,
    )

    def _number_sub(match: re.Match[str]) -> str:
        converted = _replace_zh_number_match(match.group(0))
        if converted == match.group(0):
            return converted
        # "basketball一个" is a word and a number. As digits the two would become one token.
        before, after = text[: match.start()][-1:], text[match.end() :][:1]
        return (
            (" " if before.isascii() and before.isalpha() else "")
            + converted
            + (" " if after.isascii() and after.isalpha() else "")
        )

    text = _ZH_NUM_RE.sub(_number_sub, text)
    # Currency normalization in Chinese
    text = re.sub(r"(\d+(?:\.\d+)?)\s*(?:美元|美金)", r"$\1", text)
    text = re.sub(r"(?:人民币|人民幣)?\s*(\d+(?:\.\d+)?)\s*(?:元|块|塊)", r"¥\1", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*欧元", r"€\1", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*英镑", r"£\1", text)
    return text


def _replace_zh_number_match(raw: str) -> str:
    if "点" in raw or "點" in raw:
        sep = "点" if "点" in raw else "點"
        int_part, frac_part = raw.split(sep, 1)
        parsed = _parse_zh_int(int_part)
        if parsed is None:
            return raw
        if not frac_part or not all(ch in _ZH_DIGITS for ch in frac_part):
            return raw
        frac_digits = "".join(str(_ZH_DIGITS[ch]) for ch in frac_part)
        return f"{parsed}.{frac_digits}"
    parsed = _parse_zh_int(raw)
    return parsed if parsed is not None else raw


def _parse_en_under_100(words: Sequence[str], idx: int) -> tuple[int, int] | None:
    if idx >= len(words):
        return None
    w = words[idx]
    if w in _EN_TENS:
        if idx + 1 < len(words) and words[idx + 1] in _EN_ONES_1_9:
            return _EN_TENS[w] + _EN_ONES_1_9[words[idx + 1]], idx + 2
        return _EN_TENS[w], idx + 1
    if w in _EN_TEENS:
        return _EN_TEENS[w], idx + 1
    if w in _EN_ONES_1_9:
        return _EN_ONES_1_9[w], idx + 1
    if w == "zero":
        return 0, idx + 1
    return None


def _parse_en_under_1000(words: Sequence[str], idx: int) -> tuple[int, int] | None:
    if idx >= len(words):
        return None
    w = words[idx]
    if (
        (w in _EN_ONES_1_9 or (w in _EN_TEENS and _EN_TEENS[w] >= 11))
        and idx + 1 < len(words)
        and words[idx + 1] == "hundred"
    ):
        lead = _EN_ONES_1_9[w] if w in _EN_ONES_1_9 else _EN_TEENS[w]
        val = lead * 100
        nxt = idx + 2
        if nxt < len(words) and words[nxt] == "and":
            sub = _parse_en_under_100(words, nxt + 1)
            if sub is not None and sub[0] > 0:
                return val + sub[0], sub[1]
            return val, nxt
        sub = _parse_en_under_100(words, nxt)
        if sub is not None and sub[0] > 0:
            return val + sub[0], sub[1]
        return val, nxt
    return _parse_en_under_100(words, idx)


def _parse_en_year_pair(words: Sequence[str], idx: int) -> tuple[str, int] | None:
    """Parse spoken 4-digit years like 'nineteen ninety nine' or 'twenty twenty four'."""
    if idx + 1 >= len(words):
        return None
    first = words[idx]
    if first not in _EN_YEAR_PREFIXES:
        return None
    first_val = _EN_YEAR_PREFIXES[first]
    nxt = words[idx + 1]
    # "twenty oh five" -> "2005"
    if nxt == "oh" and idx + 2 < len(words) and words[idx + 2] in _EN_ONES_1_9:
        if idx + 3 < len(words) and words[idx + 3] in _EN_SCALES:
            return None
        return f"{first_val}{_EN_ONES_1_9[words[idx + 2]]:02d}", idx + 3
    if nxt in _EN_TEENS or nxt in _EN_TENS:
        sub = _parse_en_under_100(words, idx + 1)
        if sub is not None and 10 <= sub[0] <= 99:
            b_val, b_end = sub
            if b_end < len(words) and words[b_end] in _EN_SCALES:
                return None
            return f"{first_val}{b_val:02d}", b_end
    return None


def _parse_en_cardinal(words: Sequence[str], idx: int) -> tuple[int, int] | None:
    """Strictly parse one valid English cardinal number starting at idx."""
    first = _parse_en_under_1000(words, idx)
    if first is None:
        return None
    val, pos = first
    if val > 0 and pos < len(words) and words[pos] in _EN_BIG_SCALES:
        scale = _EN_BIG_SCALES[words[pos]]
        total = val * scale
        last_scale = scale
        pos += 1
        while pos < len(words):
            if words[pos] == "and":
                sub = _parse_en_under_100(words, pos + 1)
                if sub is not None and sub[0] > 0:
                    if sub[1] < len(words) and words[sub[1]] in _EN_SCALES:
                        break
                    total += sub[0]
                    pos = sub[1]
                break
            nxt = _parse_en_under_1000(words, pos)
            if nxt is None or nxt[0] == 0:
                break
            nv, npos = nxt
            if npos < len(words) and words[npos] in _EN_BIG_SCALES:
                sc = _EN_BIG_SCALES[words[npos]]
                if sc >= last_scale:
                    break
                total += nv * sc
                last_scale = sc
                pos = npos + 1
            else:
                total += nv
                pos = npos
                break
        return total, pos
    return val, pos


def _replace_en_numbers(text: str) -> str:
    # Split hyphenated number words like "twenty-one" -> "twenty one"
    text = re.sub(
        r"\b("
        + "|".join(sorted(_EN_TENS))
        + r")-("
        + "|".join(sorted(_EN_ONES_1_9))
        + r")\b",
        r"\1 \2",
        text,
        flags=re.IGNORECASE,
    )
    # A dot inside a word belongs to it ("3.5"). A dot after it ends the sentence ("at nine.").
    tokens = re.findall(r"[A-Za-z0-9']+(?:\.[A-Za-z0-9']+)*|[^A-Za-z0-9']+", text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low in _EN_NUM_WORDS and low != "oh":
            # Collect a contiguous whitespace-separated run of candidate words.
            word_positions: list[int] = [i]
            words: list[str] = [low]
            j = i + 1
            while j + 1 < len(tokens) and tokens[j].isspace():
                nxt = tokens[j + 1].lower()
                if nxt in _EN_NUM_WORDS or nxt in ("and", "point"):
                    word_positions.append(j + 1)
                    words.append(nxt)
                    j += 2
                else:
                    break

            year = _parse_en_year_pair(words, 0)
            if year is not None:
                num_str, consumed = year
                end_tok = word_positions[consumed - 1] + 1
                out.append(num_str)
                i = end_tok
                continue

            card = _parse_en_cardinal(words, 0)
            if card is not None:
                val, consumed = card
                # Handle decimals like "three point five"
                if (
                    consumed + 1 < len(words)
                    and words[consumed] == "point"
                    and words[consumed + 1] in _EN_SMALL
                    and _EN_SMALL[words[consumed + 1]] < 10
                ):
                    frac: list[str] = []
                    k = consumed + 1
                    while (
                        k < len(words)
                        and words[k] in _EN_SMALL
                        and _EN_SMALL[words[k]] < 10
                    ):
                        frac.append(str(_EN_SMALL[words[k]]))
                        k += 1
                    out.append(f"{val}.{''.join(frac)}")
                    i = word_positions[k - 1] + 1
                else:
                    out.append(str(val))
                    i = word_positions[consumed - 1] + 1
                continue
        out.append(tokens[i])
        i += 1
    merged = "".join(out)
    # Remove thousands commas inside digits: 1,200 -> 1200
    merged = re.sub(r"(?<=\d),(?=\d{3}\b)", "", merged)
    # Percent and currency normalization
    merged = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*(?:per\s*cent|percent)\b",
        r"\1%",
        merged,
        flags=re.IGNORECASE,
    )
    merged = re.sub(
        r"\b(\d+)\s+dollars?\s+(?:and\s+)?(\d{1,2})\s+cents?\b",
        lambda m: f"${m.group(1)}.{int(m.group(2)):02d}",
        merged,
        flags=re.IGNORECASE,
    )
    merged = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*dollars?\b", r"$\1", merged, flags=re.IGNORECASE
    )
    merged = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*euros?\b", r"€\1", merged, flags=re.IGNORECASE
    )
    merged = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*pounds?\b", r"£\1", merged, flags=re.IGNORECASE
    )
    merged = re.sub(r"\b(\d+(?:\.\d+)?)\s*yen\b", r"¥\1", merged, flags=re.IGNORECASE)
    merged = re.sub(r"\$\s+(\d+(?:\.\d+)?)", r"$\1", merged)
    merged = re.sub(r"€\s+(\d+(?:\.\d+)?)", r"€\1", merged)
    merged = re.sub(r"£\s+(\d+(?:\.\d+)?)", r"£\1", merged)
    merged = re.sub(r"¥\s+(\d+(?:\.\d+)?)", r"¥\1", merged)
    return merged


def normalize_eval_text(text: str, language: str) -> str:
    """Apply NORMALIZER='1' (numbers, percent, currency) without CJK script conversion."""
    folded = unicodedata.normalize("NFKC", text)
    if language == "en":
        return _replace_en_numbers(folded)
    if language == "zh":
        return _replace_zh_numbers(folded)
    # zh-en / mixed: normalize both English and Chinese numbers/currency/percent
    return _replace_en_numbers(_replace_zh_numbers(folded))


def _tokenize_normalized(text: str, language: str) -> list[str]:
    norm = normalize_eval_text(text, language)
    if language == "en":
        # Preserve currency symbols and percent signs attached to numbers
        return re.findall(
            r"[$€£¥]?\d+(?:\.\d+)?%?|[a-z0-9]+(?:'[a-z0-9]+)*", norm.lower()
        )
    # Keep normalized numbers (with currency, decimal point, and %) as single tokens in zh and mixed.
    return re.findall(
        r"[$€£¥]?\d+(?:\.\d+)?%?|[\u3400-\u9fff]|[a-z0-9]+(?:'[a-z0-9]+)*",
        norm.lower(),
    )


def _tokenize_raw(text: str, language: str) -> list[str]:
    if language == "en":
        return normalize_english_words(text)
    if language == "zh":
        return normalize_chinese_chars(text)
    return normalize_mixed_tokens(text)


def _first_token(text: str, language: str) -> str | None:
    tokens = _tokenize_raw(text, language)
    return tokens[0] if tokens else None


def _score_tokens(
    ref_tokens: Sequence[str], hyp_tokens: Sequence[str]
) -> ErrorRateResult:
    subs, dels, ins = align_edit_ops(ref_tokens, hyp_tokens)
    ref_len = len(ref_tokens)
    hyp_len = len(hyp_tokens)
    rate = (
        (0.0 if hyp_len == 0 else 1.0)
        if ref_len == 0
        else (subs + dels + ins) / ref_len
    )
    return ErrorRateResult(
        rate=rate,
        substitutions=subs,
        deletions=dels,
        insertions=ins,
        reference_length=ref_len,
        hypothesis_length=hyp_len,
    )


def _align_dp_exact(r: Sequence[str], h: Sequence[str]) -> tuple[list[bool], int, int, int]:
    """Exact Levenshtein alignment using 2-row rolling DP and 1-byte op table."""
    rm, hn = len(r), len(h)
    if rm == 0:
        return [], 0, 0, hn
    if hn == 0:
        return [False] * rm, 0, rm, 0

    base = rm + hn + 2
    stride = hn + 1
    op = bytearray((rm + 1) * stride)
    prev = [j * base for j in range(stride)]
    for j in range(1, stride):
        op[j] = 3
    for i in range(1, rm + 1):
        ri = r[i - 1]
        row_off = i * stride
        cur = [0] * stride
        cur[0] = i * base
        op[row_off] = 2
        for j in range(1, stride):
            if ri == h[j - 1]:
                best = prev[j - 1]
                code = 0
            else:
                best = prev[j - 1] + base + 1
                code = 1
            del_cost = prev[j] + base
            if del_cost < best:
                best, code = del_cost, 2
            ins_cost = cur[j - 1] + base
            if ins_cost < best:
                best, code = ins_cost, 3
            cur[j] = best
            op[row_off + j] = code
        prev = cur

    matched = [False] * rm
    subs = dels = ins = 0
    i, j = rm, hn
    while i > 0 or j > 0:
        code = op[i * stride + j]
        if code == 0:
            matched[i - 1] = True
            i -= 1
            j -= 1
        elif code == 1:
            subs += 1
            i -= 1
            j -= 1
        elif code == 2:
            dels += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return matched, subs, dels, ins


def _align_ref_matches(ref_tokens: Sequence[str], hyp_tokens: Sequence[str]) -> tuple[list[bool], int, int, int]:
    """Return (per_ref_matched, subs, dels, ins) via fast memory-bounded Levenshtein alignment."""
    m, n = len(ref_tokens), len(hyp_tokens)
    if m == 0:
        return [], 0, 0, n
    if n == 0:
        return [False] * m, 0, m, 0

    prefix = 0
    while prefix < m and prefix < n and ref_tokens[prefix] == hyp_tokens[prefix]:
        prefix += 1
    suffix = 0
    while (
        suffix < (m - prefix)
        and suffix < (n - prefix)
        and ref_tokens[m - 1 - suffix] == hyp_tokens[n - 1 - suffix]
    ):
        suffix += 1

    r = ref_tokens[prefix : m - suffix]
    h = hyp_tokens[prefix : n - suffix]
    rm, hn = len(r), len(h)
    if rm == 0 and hn == 0:
        return [True] * m, 0, 0, 0

    if rm * hn <= 250_000:
        mid_matched, subs, dels, ins = _align_dp_exact(r, h)
        return [True] * prefix + mid_matched + [True] * suffix, subs, dels, ins

    matcher = difflib.SequenceMatcher(None, r, h, autojunk=False)
    anchors = [blk for blk in matcher.get_matching_blocks() if blk.size >= 3]
    mid_matched: list[bool] = []
    subs = dels = ins = 0
    ri = hi = 0
    for blk in anchors:
        gm, gs, gd, gi = _align_dp_exact(r[ri : blk.a], h[hi : blk.b])
        mid_matched.extend(gm)
        subs += gs
        dels += gd
        ins += gi
        mid_matched.extend([True] * blk.size)
        ri = blk.a + blk.size
        hi = blk.b + blk.size
    gm, gs, gd, gi = _align_dp_exact(r[ri:], h[hi:])
    mid_matched.extend(gm)
    subs += gs
    dels += gd
    ins += gi
    return [True] * prefix + mid_matched + [True] * suffix, subs, dels, ins


def _is_cjk_token(tok: str) -> bool:
    return any("\u3400" <= ch <= "\u9fff" for ch in tok)


def _is_latin_word_token(tok: str) -> bool:
    return any("a" <= ch <= "z" for ch in tok.lower())


def _score_embedded_words_clip(
    reference: str,
    hypothesis: str,
    explicit_embedded: Sequence[str] | None = None,
) -> tuple[int, int]:
    """Score embedded words in a mixed-language clip.

    Two modes:
    - Explicit (``explicit_embedded`` non-empty): counts distinct non-overlapping
      normalized token-sequence occurrences in ``hypothesis`` (presence/multiset match
      supporting multi-word phrases even if reordered).
    - Automatic (default): extracts Latin words in CJK-dominant references (or CJK
      characters in Latin-dominant references) and verifies each token in context via
      optimal edit-distance alignment backtrace against ``hypothesis``.
    """
    if explicit_embedded:
        cleaned = [w for w in explicit_embedded if isinstance(w, str) and w.strip()]
        if cleaned:
            hyp_tokens = _tokenize_normalized(hypothesis, "mixed")
            hits = 0
            total = 0
            used = [False] * len(hyp_tokens)
            for item in cleaned:
                target = _tokenize_normalized(item, "mixed")
                if not target:
                    continue
                total += 1
                tlen = len(target)
                for idx in range(0, len(hyp_tokens) - tlen + 1):
                    if not any(used[idx : idx + tlen]) and hyp_tokens[idx : idx + tlen] == target:
                        hits += 1
                        for k in range(idx, idx + tlen):
                            used[k] = True
                        break
            return hits, total

    ref_tokens = _tokenize_normalized(reference, "mixed")
    if not ref_tokens:
        return 0, 0
    cjk_indices = [i for i, tok in enumerate(ref_tokens) if _is_cjk_token(tok)]
    latin_indices = [i for i, tok in enumerate(ref_tokens) if _is_latin_word_token(tok)]
    if not cjk_indices or not latin_indices:
        return 0, 0
    embedded_indices = latin_indices if len(cjk_indices) >= len(latin_indices) else cjk_indices
    hyp_tokens = _tokenize_normalized(hypothesis, "mixed")
    matched, _, _, _ = _align_ref_matches(ref_tokens, hyp_tokens)
    correct = sum(1 for i in embedded_indices if matched[i])
    return correct, len(embedded_indices)


def _partition_hyp_tokens_by_clips(
    ref_token_lists: Sequence[Sequence[str]],
    hyp_tokens: Sequence[str],
) -> list[list[str]]:
    """Partition ``hyp_tokens`` across clips by optimal Levenshtein alignment.

    Prevents a single merged commit that overlaps multiple clips from being double-counted
    against every overlapping clip's category score.
    """
    n_clips = len(ref_token_lists)
    if n_clips == 0:
        return []
    if n_clips == 1:
        return [list(hyp_tokens)]

    flat_ref: list[str] = []
    owner: list[int] = []
    for clip_idx, toks in enumerate(ref_token_lists):
        flat_ref.extend(toks)
        owner.extend([clip_idx] * len(toks))

    m, n = len(flat_ref), len(hyp_tokens)
    buckets: list[list[str]] = [[] for _ in range(n_clips)]
    if n == 0:
        return buckets
    if m == 0:
        buckets[0].extend(hyp_tokens)
        return buckets

    base = m + n + 2
    dp: list[list[int]] = [[0] * (n + 1) for _ in range(m + 1)]
    op: list[list[int]] = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(1, m + 1):
        dp[i][0] = i * base
        op[i][0] = 2
    for j in range(1, n + 1):
        dp[0][j] = j * base
        op[0][j] = 3
    for i in range(1, m + 1):
        ri = flat_ref[i - 1]
        dp_i, dp_prev, op_i = dp[i], dp[i - 1], op[i]
        for j in range(1, n + 1):
            if ri == hyp_tokens[j - 1]:
                best, code = dp_prev[j - 1], 0
            else:
                best, code = dp_prev[j - 1] + base + 1, 1
            if dp_prev[j] + base < best:
                best, code = dp_prev[j] + base, 2
            if dp_i[j - 1] + base < best:
                best, code = dp_i[j - 1] + base, 3
            dp_i[j], op_i[j] = best, code

    assigned: list[tuple[int, str]] = []
    i, j = m, n
    while i > 0 or j > 0:
        code = op[i][j]
        if code in (0, 1):
            assigned.append((owner[i - 1], hyp_tokens[j - 1]))
            i -= 1
            j -= 1
        elif code == 2:
            i -= 1
        else:
            clip_idx = owner[i - 1] if i > 0 else owner[0]
            assigned.append((clip_idx, hyp_tokens[j - 1]))
            j -= 1
    for clip_idx, tok in reversed(assigned):
        buckets[clip_idx].append(tok)
    return buckets


def _first_voiced_sample(pcm: bytes, *, vad: Any = None, max_sample: int | None = None) -> int:
    """Return the sample offset of the first voiced frame in ``pcm`` (for onset at sample 0)."""
    n_samples = len(pcm) // 2
    if n_samples == 0:
        return 0
    limit = n_samples if max_sample is None else min(n_samples, max_sample)
    if vad is not None:
        frame_samples = int(getattr(vad, "frame_samples", _FRAME_SAMPLES))
        frame_bytes = frame_samples * 2
        if hasattr(vad, "reset"):
            vad.reset()
        found: int | None = None
        for idx, off in enumerate(range(0, min(len(pcm), (limit + frame_samples) * 2) - frame_bytes + 1, frame_bytes)):
            if vad.probability(pcm[off : off + frame_bytes]) >= 0.5:
                found = idx * frame_samples
                break
        if hasattr(vad, "reset"):
            vad.reset()
        if found is not None:
            return min(limit, found)
    return 0


def _summarize_embedded(correct: int, total: int) -> dict[str, int | float | None]:
    if total <= 0:
        return {"correct": 0, "total": 0, "accuracy": None, "error_rate": None}
    acc = correct / total
    return {
        "correct": correct,
        "total": total,
        "accuracy": round(acc, 6),
        "error_rate": round(1.0 - acc, 6),
    }


def _aggregate_error_rates(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    subs = sum(int(x["substitutions"]) for x in items)
    dels = sum(int(x["deletions"]) for x in items)
    ins = sum(int(x["insertions"]) for x in items)
    ref_len = sum(int(x["reference_length"]) for x in items)
    hyp_len = sum(int(x["hypothesis_length"]) for x in items)
    rate = (
        (0.0 if hyp_len == 0 else 1.0)
        if ref_len == 0
        else (subs + dels + ins) / ref_len
    )
    return {
        "rate": round(rate, 6),
        "substitutions": subs,
        "deletions": dels,
        "insertions": ins,
        "reference_length": ref_len,
        "hypothesis_length": hyp_len,
    }


def _word_level_review_counts(
    ref_tokens: Sequence[str],
    before_tokens: Sequence[str],
    after_tokens: Sequence[str],
) -> dict[str, int]:
    """Compare before/after review tokens against reference tokens."""
    matched_before, s_b, d_b, i_b = _align_ref_matches(ref_tokens, before_tokens)
    matched_after, s_a, d_a, i_a = _align_ref_matches(ref_tokens, after_tokens)
    corrected = 0
    missed = 0
    damaged = 0
    correct_reviewed = 0
    for ok_b, ok_a in zip(matched_before, matched_after):
        if ok_b:
            correct_reviewed += 1
            if not ok_a:
                damaged += 1
        else:
            if ok_a:
                corrected += 1
            else:
                missed += 1
    if i_a > i_b:
        damaged += i_a - i_b
    return {
        "corrected_words": corrected,
        "missed_words": missed,
        "damaged_words": damaged,
        "correct_words_reviewed": correct_reviewed,
        "errors_before": s_b + d_b + i_b,
        "errors_after": s_a + d_a + i_a,
    }


def _summarize_review_counts(counts: dict[str, int], applied_edits: int, rate_before: float, rate_after: float) -> dict[str, Any]:
    err_b = counts["errors_before"]
    err_a = counts["errors_after"]
    corr_rev = counts["correct_words_reviewed"]
    damaged = counts["damaged_words"]
    return {
        "applied_edits": applied_edits,
        "corrected_words": counts["corrected_words"],
        "missed_words": counts["missed_words"],
        "damaged_words": damaged,
        "correct_words_reviewed": corr_rev,
        "errors_before": err_b,
        "errors_after": err_a,
        "errors_removed_rate": round((err_b - err_a) / err_b, 6) if err_b > 0 else None,
        "damage_rate_per_2000": round((damaged / corr_rev) * 2000.0, 6) if corr_rev > 0 else None,
        "error_rate_before": round(rate_before, 6),
        "error_rate_after": round(rate_after, 6),
    }


def count_script_mismatch(reference: str, hypothesis: str) -> dict[str, int]:
    """Report Simplified vs Traditional Chinese character mismatches without rewriting."""
    ref_simp = sum(1 for ch in reference if ch in _SIMP_TO_TRAD)
    ref_trad = sum(1 for ch in reference if ch in _TRAD_TO_SIMP)
    hyp_simp = sum(1 for ch in hypothesis if ch in _SIMP_TO_TRAD)
    hyp_trad = sum(1 for ch in hypothesis if ch in _TRAD_TO_SIMP)
    ref_chars = set(reference)
    hyp_chars = set(hypothesis)
    mismatched_pairs = 0
    for ch in hyp_chars:
        if (
            ch in _TRAD_TO_SIMP
            and _TRAD_TO_SIMP[ch] in ref_chars
            and ch not in ref_chars
        ):
            mismatched_pairs += 1
        elif (
            ch in _SIMP_TO_TRAD
            and _SIMP_TO_TRAD[ch] in ref_chars
            and ch not in ref_chars
        ):
            mismatched_pairs += 1
    opposite = (ref_simp > ref_trad and hyp_trad > hyp_simp) or (
        ref_trad > ref_simp and hyp_simp > hyp_trad
    )
    return {
        "mismatched_chars": mismatched_pairs,
        "opposite_script": 1 if opposite else 0,
    }


def _percentile(sorted_vals: Sequence[float], q: float) -> float:
    n = len(sorted_vals)
    idx = min(n - 1, max(0, math.ceil(q * n) - 1))
    return float(sorted_vals[idx])


def summarize_samples(samples: Sequence[float]) -> dict[str, float | int | None]:
    """Compute nearest-rank summary stats. p95 needs n >= 20; p99 needs n >= 100."""
    vals = sorted(float(x) for x in samples)
    n = len(vals)
    if n == 0:
        return {"n": 0, "median": None, "p95": None, "p99": None, "max": None}
    mid = vals[n // 2] if n % 2 == 1 else (vals[n // 2 - 1] + vals[n // 2]) / 2.0
    return {
        "n": n,
        "median": round(mid, 3),
        "p95": round(_percentile(vals, 0.95), 3) if n >= 20 else None,
        "p99": round(_percentile(vals, 0.99), 3) if n >= 100 else None,
        "max": round(vals[-1], 3),
    }


class ContinuousVad:
    """Hears speech in every frame: a recording without a pause."""

    frame_samples = _FRAME_SAMPLES
    name = "continuous"

    def probability(self, frame: bytes) -> float:
        return 1.0

    def reset(self) -> None:
        pass


def prefix_error(preview: Sequence[str], final: Sequence[str]) -> float:
    """Edit distance of a preview to the best matching start of the final, as a share of the preview."""
    if not preview:
        return 0.0
    row = list(range(len(final) + 1))
    for i, token in enumerate(preview, 1):
        previous, row = row, [i]
        for j, other in enumerate(final, 1):
            row.append(
                min(previous[j] + 1, row[-1] + 1, previous[j - 1] + (token != other))
            )
    return min(row) / len(preview)


def _summarize_prefix_errors(errors: Sequence[float]) -> dict[str, float | int | None]:
    return {
        "partials": len(errors),
        "mean": round(sum(errors) / len(errors), 6) if errors else None,
    }


def summarize_ranges(
    ranges: Sequence[tuple[int, int, bool]],
) -> dict[str, float | int]:
    """Audio sent to the engine. Repeated: what was sent beyond the first time, so sent minus unique."""
    unique = end = 0
    for start, stop, _ in sorted(ranges):
        unique += max(0, stop - max(start, end))
        end = max(end, stop)
    partial = sum(stop - start for start, stop, final in ranges if not final)
    final_samples = sum(stop - start for start, stop, final in ranges if final)
    sent = partial + final_samples
    return {
        "partial_requests": sum(not final for *_, final in ranges),
        "partial_seconds": round(partial / SAMPLE_RATE, 3),
        "final_requests": sum(final for *_, final in ranges),
        "final_seconds": round(final_samples / SAMPLE_RATE, 3),
        "sent_seconds": round(sent / SAMPLE_RATE, 3),
        "unique_seconds": round(unique / SAMPLE_RATE, 3),
        "repeated_seconds": round((sent - unique) / SAMPLE_RATE, 3),
    }


def _add_up(parts: Sequence[dict[str, Any] | None]) -> dict[str, Any] | None:
    """The sum of counters with the same names. Unknown when one part is unknown."""
    known = [part for part in parts if part is not None]
    if not known or len(known) < len(parts):
        return None
    return {name: round(sum(part[name] for part in known), 3) for name in known[0]}


def _read_audio_pcm(path: Path, row_idx: int) -> bytes:
    """Read a WAV (or soundfile-supported audio) as 16 kHz mono PCM16 bytes without leaking paths."""
    try:
        return b"".join(iter_wav_pcm(path, resample=True))
    except InvalidAudioError:
        try:
            import numpy as np
            import soundfile as sf
        except ImportError:
            raise InvalidAudioError(
                f"Unsupported audio format at manifest index {row_idx}"
            ) from None
        try:
            data, sr = sf.read(str(path), dtype="float32")
        except Exception:
            raise InvalidAudioError(
                f"Unreadable audio fixture at manifest index {row_idx}"
            ) from None
        if data.ndim > 1:
            data = data.mean(axis=1)
        if sr != SAMPLE_RATE:
            raise InvalidAudioError(
                f"Expected 16 kHz audio at manifest index {row_idx}"
            )
        clipped = np.clip(data, -1.0, 1.0)
        return (clipped * 32767.0).astype("<i2").tobytes()
    except OSError:
        raise OSError(f"Unreadable audio fixture at manifest index {row_idx}") from None


def _low_noise_pcm(seconds: float, seed: int) -> bytes:
    rng = random.Random(seed)
    count = int(seconds * SAMPLE_RATE)
    samples = [
        max(-32768, min(32767, round(rng.gauss(0.0, _LOW_NOISE_RMS))))
        for _ in range(count)
    ]
    return struct.pack(f"<{count}h", *samples)


def _last_voiced_sample(
    pcm: bytes, threshold_ratio: float = 0.02, *, vad: Any = None
) -> int:
    """Return the sample offset of the last voiced frame within a clip.

    Uses a neural VAD when provided; otherwise estimates per-frame RMS against
    the clip's noise floor so added white noise does not mask the true speech end.
    """
    n_samples = len(pcm) // 2
    if n_samples == 0:
        return 0
    if vad is not None and getattr(vad, "name", "") == "silero":
        frame_samples = int(getattr(vad, "frame_samples", _FRAME_SAMPLES))
        frame_bytes = frame_samples * 2
        vad.reset()
        last_active = -1
        for idx, off in enumerate(range(0, len(pcm) - frame_bytes + 1, frame_bytes)):
            if vad.probability(pcm[off : off + frame_bytes]) >= 0.35:
                last_active = idx
        vad.reset()
        if last_active >= 0:
            return min(n_samples, (last_active + 1) * frame_samples)

    frame_dbs: list[float] = []
    full_scale_sq = 32768.0 * 32768.0
    for off in range(0, n_samples * 2, _FRAME_BYTES):
        chunk = pcm[off : off + _FRAME_BYTES]
        count = len(chunk) // 2
        if count == 0:
            continue
        if sys.byteorder == "little":
            samples = memoryview(chunk).cast("h")
            energy = sum(s * s for s in samples)
        else:
            energy = sum(s * s for (s,) in struct.iter_unpack("<h", chunk))
        mean_sq = energy / count
        db = -120.0 if mean_sq <= 0.0 else 10.0 * math.log10(mean_sq / full_scale_sq)
        frame_dbs.append(db)

    if not frame_dbs:
        return n_samples
    peak_db = max(frame_dbs)
    if peak_db <= -100.0:
        return n_samples
    sorted_dbs = sorted(frame_dbs)
    floor_db = sorted_dbs[max(0, (len(sorted_dbs) - 1) // 10)]
    if peak_db - floor_db < 6.0:
        return n_samples
    ratio_db = 20.0 * math.log10(max(1e-6, threshold_ratio))
    cutoff_db = max(peak_db + ratio_db, floor_db + 6.0)
    for idx in range(len(frame_dbs) - 1, -1, -1):
        if frame_dbs[idx] >= cutoff_db:
            return min(n_samples, (idx + 1) * _FRAME_SAMPLES)
    return n_samples


def _extract_entity_labels(row: dict[str, Any]) -> dict[str, list[str]]:
    categories = (
        "numbers",
        "currency",
        "amounts",
        "dates",
        "negation",
        "names",
        "acronyms",
        "technical_terms",
        "homophones",
        "embedded_words",
    )
    found: dict[str, list[str]] = {}
    nested = row.get("entities")
    if isinstance(nested, dict):
        for cat in categories:
            vals = nested.get(cat)
            if isinstance(vals, list) and all(isinstance(v, str) for v in vals):
                found[cat] = list(vals)
    for cat in categories:
        vals = row.get(cat)
        if isinstance(vals, list) and all(isinstance(v, str) for v in vals):
            found.setdefault(cat, []).extend(vals)
    nouns = row.get("proper_nouns")
    if isinstance(nouns, list) and all(isinstance(v, str) for v in nouns):
        found.setdefault("names", []).extend(nouns)
    return found


def _extract_categories(row: dict[str, Any]) -> list[str]:
    cats: list[str] = []
    cat = row.get("category")
    if isinstance(cat, str) and cat.strip():
        cats.append(cat.strip())
    tags = row.get("tags")
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, str) and tag.strip() and tag.strip() not in cats:
                cats.append(tag.strip())
    return cats


def _validate_manifest(rows: object) -> list[dict[str, Any]]:
    if not isinstance(rows, list) or not rows:
        raise ValueError("Expected a non-empty manifest array")
    req_fields = ("language", "device", "noise", "model", "wav")
    validated: list[dict[str, Any]] = []
    for row in rows:
        if (
            not isinstance(row, dict)
            or not all(
                isinstance(row.get(k), str) and row[k].strip() for k in req_fields
            )
            or not isinstance(row.get("reference"), str)
        ):
            raise ValueError(
                "Each fixture needs language, device, noise, model, wav, and reference strings"
            )
        if row["language"] not in ("en", "zh", "zh-en", "mixed"):
            raise ValueError("Supported languages: en, zh, zh-en, mixed")
        validated.append(row)
    return validated


class _VirtualClockController:
    """Drive a live session on a deterministic 1x virtual clock with real engine wall times."""

    def __init__(self, frame_samples: int = _FRAME_SAMPLES) -> None:
        self._frame_sec = frame_samples / SAMPLE_RATE
        self._cond = threading.Condition()
        self._audio_t = 0.0
        self._vad_frames = 0
        self._virtual_free = 0.0
        self._measuring = False
        self._holding: dict[str, Any] | None = None
        self._pending_deliver = 0
        self._feeder_done = False
        self._stopped = False
        self._submitted_count = 0
        self._call_done_t: dict[tuple[int, int, bool], float] = {}
        self._partial_done_t: dict[int, float] = {}
        self._submit_t: dict[tuple[int, int, bool], float] = {}
        self._call_timing: dict[tuple[int, int, bool], tuple[float, float, float, float, float]] = {}
        self._partial_timing: dict[int, tuple[float, float, float, float, float]] = {}
        self._job_keys: dict[int, tuple[int, int, bool]] = {}
        self.ranges: list[tuple[int, int, bool]] = []  # What the session asked for, also when it withdrew it later.

    def stop(self) -> None:
        with self._cond:
            self._stopped = True
            if self._holding is not None:
                self._holding["released"] = True
            self._cond.notify_all()

    def finish_feeding(self) -> None:
        with self._cond:
            self._feeder_done = True
            if self._holding is not None:
                self._holding["released"] = True
            self._cond.notify_all()

    def done_time(
        self, start_sample: int, end_sample: int, final: bool
    ) -> float | None:
        """A partial can decode only the end of its utterance, so its end names it. No two have the same one."""
        with self._cond:
            if final:
                return self._call_done_t.get((start_sample, end_sample, True))
            return self._partial_done_t.get(end_sample)

    def call_timing(
        self, start_sample: int, end_sample: int, final: bool
    ) -> tuple[float, float, float, float, float] | None:
        """Return (submit_t, start_t, done_t, queue_wait_ms, engine_time_ms) if recorded."""
        with self._cond:
            if final:
                return self._call_timing.get((start_sample, end_sample, True))
            return self._partial_timing.get(end_sample)

    def _finished(
        self,
        key: tuple[int, int, bool],
        done_t: float,
        *,
        submit_t: float,
        start_t: float,
        dt: float,
    ) -> None:
        self._virtual_free = done_t
        self._call_done_t[key] = done_t
        timing = (submit_t, start_t, done_t, max(0.0, (start_t - submit_t) * 1000.0), dt * 1000.0)
        self._call_timing[key] = timing
        if not key[2]:
            self._partial_done_t[key[1]] = done_t
            self._partial_timing[key[1]] = timing

    def wrap_engine_factory(self, base_factory: Callable[[], Any]) -> Callable[[], Any]:
        ctrl = self

        def _make() -> Any:
            inner = base_factory()

            class _TimedEngine:
                info = inner.info

                def run(self, request: Any) -> Any:
                    with ctrl._cond:
                        is_warmup = ctrl._submitted_count == 0
                    if is_warmup:
                        return inner.run(request)
                    req_end = request.start_sample + len(request.pcm) // 2
                    req_t = req_end / SAMPLE_RATE
                    key = (request.start_sample, req_end, bool(request.final))
                    with ctrl._cond:
                        submit_t = ctrl._submit_t.get(key, req_t)
                        ctrl._measuring = True
                        ctrl._cond.notify_all()
                    t0 = time.perf_counter()
                    try:
                        res = inner.run(request)
                    except BaseException:
                        dt = time.perf_counter() - t0
                        with ctrl._cond:
                            start_t = max(submit_t, ctrl._virtual_free)
                            done_t = start_t + dt
                            ctrl._finished(key, done_t, submit_t=submit_t, start_t=start_t, dt=dt)
                            ctrl._measuring = False
                            ctrl._cond.notify_all()
                        raise
                    dt = time.perf_counter() - t0
                    with ctrl._cond:
                        start_t = max(submit_t, ctrl._virtual_free)
                        done_t = start_t + dt
                        ctrl._finished(key, done_t, submit_t=submit_t, start_t=start_t, dt=dt)
                        ctrl._measuring = False
                        hold: dict[str, Any] = {
                            "key": key,
                            "done_t": done_t,
                            "released": False,
                            "withdrawn": False,
                            "counted_deliver": False,
                        }
                        ctrl._holding = hold
                        ctrl._cond.notify_all()
                        while (
                            not hold["released"]
                            and not hold["withdrawn"]
                            and not ctrl._feeder_done
                            and not ctrl._stopped
                            and ctrl._audio_t < done_t
                        ):
                            if request.cancelled():
                                hold["withdrawn"] = True
                                break
                            ctrl._cond.wait(timeout=0.02)
                        if ctrl._holding is hold:
                            ctrl._holding = None
                        ctrl._cond.notify_all()
                    return res

                def close(self) -> None:
                    inner.close()

            if hasattr(inner, "open"):
                class _TimedIncrementalEngine(_TimedEngine):
                    def open(self, request: Any) -> Any:
                        with ctrl._cond:
                            ctrl._measuring = True
                            ctrl._cond.notify_all()
                        t_open = time.perf_counter()
                        try:
                            inner_dec = inner.open(request)
                        except BaseException:
                            with ctrl._cond:
                                ctrl._measuring = False
                                ctrl._cond.notify_all()
                            raise
                        open_dt = time.perf_counter() - t_open
                        start_sample = int(request.start_sample)
                        pushed_samples = len(request.pcm) // 2
                        # Accumulates (key_final, dt_so_far) when a final request does push(delta) then finish().
                        pending_final: tuple[tuple[int, int, bool], float] | None = None

                        def _hold_and_finish(key: tuple[int, int, bool], submit_t: float, dt: float) -> None:
                            with ctrl._cond:
                                start_t = max(submit_t, ctrl._virtual_free)
                                done_t = start_t + dt
                                ctrl._finished(key, done_t, submit_t=submit_t, start_t=start_t, dt=dt)
                                ctrl._measuring = False
                                hold: dict[str, Any] = {
                                    "key": key,
                                    "done_t": done_t,
                                    "released": False,
                                    "withdrawn": False,
                                    "counted_deliver": False,
                                }
                                ctrl._holding = hold
                                ctrl._cond.notify_all()
                                while (
                                    not hold["released"]
                                    and not hold["withdrawn"]
                                    and not ctrl._feeder_done
                                    and not ctrl._stopped
                                    and ctrl._audio_t < done_t
                                ):
                                    if request.cancelled():
                                        hold["withdrawn"] = True
                                        break
                                    ctrl._cond.wait(timeout=0.02)
                                if ctrl._holding is hold:
                                    ctrl._holding = None
                                ctrl._cond.notify_all()

                        class _TimedDecoder:
                            def push(self, pcm: bytes) -> Any:
                                nonlocal pushed_samples, open_dt, pending_final
                                pushed_samples += len(pcm) // 2
                                end_sample = start_sample + pushed_samples
                                req_t = end_sample / SAMPLE_RATE
                                partial_key = (start_sample, end_sample, False)
                                final_key = (start_sample, end_sample, True)
                                with ctrl._cond:
                                    is_final_delta = (
                                        final_key in ctrl._submit_t
                                        and partial_key not in ctrl._submit_t
                                    )
                                    submit_t = ctrl._submit_t.get(
                                        final_key if is_final_delta else partial_key,
                                        req_t,
                                    )
                                    ctrl._measuring = True
                                    ctrl._cond.notify_all()
                                t0 = time.perf_counter()
                                try:
                                    res = inner_dec.push(pcm)
                                except BaseException:
                                    dt = (time.perf_counter() - t0) + open_dt
                                    open_dt = 0.0
                                    pending_final = None
                                    err_key = final_key if is_final_delta else partial_key
                                    with ctrl._cond:
                                        start_t = max(submit_t, ctrl._virtual_free)
                                        done_t = start_t + dt
                                        ctrl._finished(err_key, done_t, submit_t=submit_t, start_t=start_t, dt=dt)
                                        ctrl._measuring = False
                                        ctrl._cond.notify_all()
                                    raise
                                dt = (time.perf_counter() - t0) + open_dt
                                open_dt = 0.0
                                if is_final_delta:
                                    # Final delta push is part of the same request as finish():
                                    # keep _measuring=True and do NOT hold or record a separate partial.
                                    prev_dt = pending_final[1] if pending_final is not None else 0.0
                                    pending_final = (final_key, prev_dt + dt)
                                    return res
                                _hold_and_finish(partial_key, submit_t, dt)
                                return res

                            def finish(self) -> Any:
                                nonlocal open_dt, pending_final
                                end_sample = start_sample + pushed_samples
                                req_t = end_sample / SAMPLE_RATE
                                key = (start_sample, end_sample, True)
                                prior_dt = open_dt
                                open_dt = 0.0
                                if pending_final is not None:
                                    prior_dt += pending_final[1]
                                    pending_final = None
                                with ctrl._cond:
                                    submit_t = ctrl._submit_t.get(key, req_t)
                                    ctrl._measuring = True
                                    ctrl._cond.notify_all()
                                t0 = time.perf_counter()
                                try:
                                    res = inner_dec.finish()
                                except BaseException:
                                    dt = prior_dt + (time.perf_counter() - t0)
                                    with ctrl._cond:
                                        start_t = max(submit_t, ctrl._virtual_free)
                                        done_t = start_t + dt
                                        ctrl._finished(key, done_t, submit_t=submit_t, start_t=start_t, dt=dt)
                                        ctrl._measuring = False
                                        ctrl._cond.notify_all()
                                    raise
                                dt = prior_dt + (time.perf_counter() - t0)
                                _hold_and_finish(key, submit_t, dt)
                                return res

                            def close(self) -> None:
                                nonlocal pending_final
                                if pending_final is not None:
                                    pending_final = None
                                    with ctrl._cond:
                                        ctrl._measuring = False
                                        ctrl._cond.notify_all()
                                inner_dec.close()

                        return _TimedDecoder()

                return _TimedIncrementalEngine()

            return _TimedEngine()

        return _make

    def wrap_vad(self, inner_vad: Any) -> Any:
        ctrl = self

        class _VirtualVad:
            frame_samples = int(getattr(inner_vad, "frame_samples", _FRAME_SAMPLES))
            name = getattr(inner_vad, "name", type(inner_vad).__name__)

            def probability(self, frame: bytes) -> float:
                with ctrl._cond:
                    while ctrl._measuring and not ctrl._stopped:
                        ctrl._cond.wait(timeout=0.05)
                prob = inner_vad.probability(frame)
                with ctrl._cond:
                    ctrl._vad_frames += 1
                    ctrl._audio_t = ctrl._vad_frames * ctrl._frame_sec
                    ctrl._cond.notify_all()
                return prob

            def reset(self) -> None:
                inner_vad.reset()

        return _VirtualVad()

    def make_host(self, engine_factory: Callable[[], Any]) -> Any:
        from local_voice_runtime.host import EngineHost

        ctrl = self

        has_on_timing = "on_timing" in inspect.signature(EngineHost.submit).parameters

        class _VirtualHost(EngineHost):
            def submit(
                self, request: Any, *, owner: Any, done: Any, on_timing: Any = None
            ) -> int:
                req_key = (
                    request.start_sample,
                    request.start_sample + len(request.pcm) // 2,
                    bool(request.final),
                )

                def _wrapped_done(value: Any) -> None:
                    try:
                        done(value)
                    finally:
                        with ctrl._cond:
                            if ctrl._pending_deliver > 0:
                                ctrl._pending_deliver -= 1
                            ctrl._cond.notify_all()

                with ctrl._cond:
                    ctrl._submitted_count += 1
                    ctrl._submit_t[req_key] = max(ctrl._audio_t, req_key[1] / SAMPLE_RATE)
                    if ctrl._holding is None:
                        ctrl._measuring = True
                if has_on_timing:
                    host_job = super().submit(
                        request, owner=owner, done=_wrapped_done, on_timing=on_timing
                    )
                else:
                    host_job = super().submit(request, owner=owner, done=_wrapped_done)
                with ctrl._cond:
                    ctrl._job_keys[host_job] = req_key
                    ctrl.ranges.append(req_key)
                return host_job

            def withdraw(self, job: int) -> None:
                with ctrl._cond:
                    req_key = ctrl._job_keys.pop(job, None)
                    hold = ctrl._holding
                    if hold is not None and (req_key is None or hold["key"] == req_key):
                        hold["withdrawn"] = True
                        hold["released"] = True
                        if hold.get("counted_deliver"):
                            hold["counted_deliver"] = False
                            if ctrl._pending_deliver > 0:
                                ctrl._pending_deliver -= 1
                        ctrl._cond.notify_all()
                super().withdraw(job)

        return _VirtualHost(self.wrap_engine_factory(engine_factory))

    def before_feed(self, next_audio_t: float) -> bool:
        with self._cond:
            while self._measuring and not self._stopped:
                self._cond.wait(timeout=0.05)
            if self._stopped:
                return False
            hold = self._holding
            if (
                hold is not None
                and not hold["withdrawn"]
                and next_audio_t >= hold["done_t"]
            ):
                hold["released"] = True
                hold["counted_deliver"] = True
                self._pending_deliver += 1
                self._cond.notify_all()
                while self._pending_deliver > 0 and not self._stopped:
                    self._cond.wait(timeout=0.05)
            return not self._stopped

    def after_feed(self, frame_index: int, full_frame: bool) -> None:
        if not full_frame:
            return
        with self._cond:
            while self._vad_frames < frame_index and not self._stopped:
                self._cond.wait(timeout=0.05)


class _RealtimeTimingRecorder:
    """Record per-request submit/queue/engine timings during real-time (pace=1) runs."""

    def __init__(self, now_fn: Callable[[], float], t_start: float) -> None:
        self._now = now_fn
        self._t_start = t_start
        self._lock = threading.Lock()
        self._submit_t: dict[tuple[int, int, bool], float] = {}
        self._call_timing: dict[tuple[int, int, bool], tuple[float, float, float, float, float]] = {}
        self._partial_timing: dict[int, tuple[float, float, float, float, float]] = {}

    def record_submit(self, key: tuple[int, int, bool]) -> None:
        ts = self._now() - self._t_start
        with self._lock:
            self._submit_t[key] = ts

    def record_run(self, key: tuple[int, int, bool], start_t: float, dt: float) -> None:
        done_t = start_t + dt
        with self._lock:
            submit_t = self._submit_t.get(key, start_t)
            timing = (submit_t, start_t, done_t, max(0.0, (start_t - submit_t) * 1000.0), dt * 1000.0)
            self._call_timing[key] = timing
            if not key[2]:
                self._partial_timing[key[1]] = timing

    def call_timing(
        self, start_sample: int, end_sample: int, final: bool
    ) -> tuple[float, float, float, float, float] | None:
        with self._lock:
            if final:
                return self._call_timing.get((start_sample, end_sample, True))
            return self._partial_timing.get(end_sample)

    def wrap_engine_factory(self, base_factory: Callable[[], Any]) -> Callable[[], Any]:
        rec = self

        def _make() -> Any:
            inner = base_factory()

            class _TimedRealtimeEngine:
                info = inner.info

                def run(self, request: Any) -> Any:
                    req_end = request.start_sample + len(request.pcm) // 2
                    key = (request.start_sample, req_end, bool(request.final))
                    start_t = rec._now() - rec._t_start
                    t0 = time.perf_counter()
                    try:
                        return inner.run(request)
                    finally:
                        dt = time.perf_counter() - t0
                        rec.record_run(key, start_t, dt)

                def close(self) -> None:
                    inner.close()

            if hasattr(inner, "open"):
                class _TimedRealtimeIncrementalEngine(_TimedRealtimeEngine):
                    def open(self, request: Any) -> Any:
                        open_start_t: float | None = rec._now() - rec._t_start
                        t_open = time.perf_counter()
                        inner_dec = inner.open(request)
                        open_dt = time.perf_counter() - t_open
                        start_sample = int(request.start_sample)
                        pushed_samples = len(request.pcm) // 2
                        pending_final: tuple[float, float] | None = None  # (start_t, dt_so_far)

                        class _TimedRtDecoder:
                            def push(self, pcm: bytes) -> Any:
                                nonlocal pushed_samples, open_start_t, open_dt, pending_final
                                pushed_samples += len(pcm) // 2
                                end_sample = start_sample + pushed_samples
                                partial_key = (start_sample, end_sample, False)
                                final_key = (start_sample, end_sample, True)
                                with rec._lock:
                                    is_final_delta = (
                                        final_key in rec._submit_t
                                        and partial_key not in rec._submit_t
                                    )
                                start_t = open_start_t if open_start_t is not None else (rec._now() - rec._t_start)
                                open_start_t = None
                                prior_open = open_dt
                                open_dt = 0.0
                                t0 = time.perf_counter()
                                try:
                                    return inner_dec.push(pcm)
                                finally:
                                    dt = prior_open + (time.perf_counter() - t0)
                                    if is_final_delta:
                                        if pending_final is None:
                                            pending_final = (start_t, dt)
                                        else:
                                            pending_final = (pending_final[0], pending_final[1] + dt)
                                    else:
                                        rec.record_run(partial_key, start_t, dt)

                            def finish(self) -> Any:
                                nonlocal open_start_t, open_dt, pending_final
                                key = (start_sample, start_sample + pushed_samples, True)
                                if pending_final is not None:
                                    start_t, prior_dt = pending_final
                                    pending_final = None
                                else:
                                    start_t = open_start_t if open_start_t is not None else (rec._now() - rec._t_start)
                                    prior_dt = open_dt
                                open_start_t = None
                                open_dt = 0.0
                                t0 = time.perf_counter()
                                try:
                                    return inner_dec.finish()
                                finally:
                                    rec.record_run(key, start_t, prior_dt + (time.perf_counter() - t0))

                            def close(self) -> None:
                                nonlocal pending_final
                                pending_final = None
                                inner_dec.close()

                        return _TimedRtDecoder()

                return _TimedRealtimeIncrementalEngine()

            return _TimedRealtimeEngine()

        return _make


def _recording_host(
    engine_factory: Callable[[], Any],
    ranges: list[tuple[int, int, bool]],
    timing_recorder: _RealtimeTimingRecorder | None = None,
) -> Any:
    """The host that a session makes for itself, with a note of each request."""
    from local_voice_runtime.host import EngineHost

    has_on_timing = "on_timing" in inspect.signature(EngineHost.submit).parameters

    class _RecordingHost(EngineHost):
        def submit(
            self, request: Any, *, owner: Any, done: Any, on_timing: Any = None
        ) -> int:
            end = request.start_sample + len(request.pcm) // 2
            req_key = (request.start_sample, end, bool(request.final))
            if timing_recorder is not None:
                timing_recorder.record_submit(req_key)
            if has_on_timing:
                job = super().submit(
                    request, owner=owner, done=done, on_timing=on_timing
                )
            else:
                job = super().submit(request, owner=owner, done=done)
            ranges.append(req_key)
            return job

    wrapped = (
        timing_recorder.wrap_engine_factory(engine_factory)
        if timing_recorder is not None
        else engine_factory
    )
    return _RecordingHost(wrapped)


def run_live_manifest(
    manifest_path: Path,
    *,
    engine_factory: Any = None,
    vad: Any = None,
    options: LiveOptions | None = None,
    pace: int = 0,
    session_cls: type[Any] | None = None,
    clock: Callable[[], float] | None = None,
    decode_ranges: bool = False,
    review_terms: Path | None = None,
) -> dict[str, Any]:
    """Run live streaming evaluation over a manifest, returning grouped aggregates only.

    `decode_ranges` adds each (start_sample, end_sample, final) that the engine was asked for.
    """
    if pace not in (0, 1):
        raise ValueError("Expected pace to be 0 (virtual clock) or 1 (real-time)")

    try:
        raw_bytes = manifest_path.read_bytes()
        raw_text = raw_bytes.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise OSError("Failed to read manifest file") from None
    manifest_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    try:
        rows = _validate_manifest(json.loads(raw_text))
    except ValueError as exc:
        raise ValueError(str(exc)) from None

    loaded_review_terms: tuple[Any, ...] | None = None
    review_fn: Any = None
    if review_terms is not None:
        from local_voice_runtime.review import (
            ReviewRequest,
            glossary_reviewer,
            load_review_terms,
            validate_review,
        )

        loaded_review_terms = load_review_terms(review_terms)
        review_fn = (glossary_reviewer(loaded_review_terms), ReviewRequest, validate_review)

    live_session_cls: type[Any] | None = None
    if session_cls is None:
        from local_voice_runtime.live import LiveSession

        session_cls = LiveSession
        live_session_cls = LiveSession
    else:
        try:
            from local_voice_runtime.live import LiveSession

            live_session_cls = LiveSession
        except ImportError:
            live_session_cls = None

    opts = options or LiveOptions()
    group_fields = ("language", "device", "noise", "model")

    grouped: dict[tuple[str, ...], list[tuple[int, dict[str, Any]]]] = {}
    for idx, row in enumerate(rows):
        origin = row.get("sample_origin") or "unspecified"
        key = (*(row[k] for k in group_fields), str(origin))
        grouped.setdefault(key, []).append((idx, row))

    now_fn = clock or time.perf_counter
    results: list[dict[str, Any]] = []
    group_ranges: list[list[tuple[int, int, bool]] | None] = []
    pooled: dict[str, list[float]] = {
        name: []
        for name in (
            "first_partial",
            "first_any_partial",
            "endpoint_to_final",
            "speech_end_to_final",
            "prefix_errors",
        )
    }
    pooled_breakdown: dict[str, dict[str, list[float]]] = {
        "first_partial": {
            "detector_wait_ms": [],
            "queue_wait_ms": [],
            "engine_time_ms": [],
        },
        "final": {
            "detector_wait_ms": [],
            "queue_wait_ms": [],
            "engine_time_ms": [],
            "endpoint_wait_ms": [],
        },
    }
    pooled_embedded = [0, 0]
    all_category_buckets: dict[str, dict[str, Any]] = {}
    pooled_review_counts: dict[str, int] = {
        "corrected_words": 0,
        "missed_words": 0,
        "damaged_words": 0,
        "correct_words_reviewed": 0,
        "errors_before": 0,
        "errors_after": 0,
    }
    pooled_review_edits = 0
    pooled_review_ref_tokens = 0
    pooled_review_before_err = 0
    pooled_review_after_err = 0

    for key, items in grouped.items():
        language, device, noise, model_label, sample_origin = key
        # Join rows of one group with 1 s of deterministic low noise into one stream.
        stream_parts: list[bytes] = []
        clip_spans: list[dict[str, Any]] = []
        cursor = 0
        for seq_idx, (row_idx, row) in enumerate(items):
            audio_path = manifest_path.parent / row["wav"]
            clip_pcm = _read_audio_pcm(audio_path, row_idx)
            clip_samples = len(clip_pcm) // 2
            if isinstance(row.get("speech_end_sample"), int):
                last_voiced = cursor + max(
                    0, min(clip_samples, int(row["speech_end_sample"]))
                )
            elif isinstance(row.get("clean_wav"), str) and row["clean_wav"].strip():
                clean_pcm = _read_audio_pcm(
                    manifest_path.parent / row["clean_wav"], row_idx
                )
                last_voiced = cursor + min(
                    clip_samples, _last_voiced_sample(clean_pcm, vad=vad)
                )
            else:
                last_voiced = cursor + _last_voiced_sample(clip_pcm, vad=vad)
            clip_spans.append(
                {
                    "start": cursor,
                    "end": cursor + clip_samples,
                    "last_voiced": last_voiced,
                    "reference": row["reference"],
                    "entities": _extract_entity_labels(row),
                    "categories": _extract_categories(row),
                }
            )
            stream_parts.append(clip_pcm)
            cursor += clip_samples
            gap_pcm = _low_noise_pcm(1.0, seed=7 + seq_idx)
            stream_parts.append(gap_pcm)
            cursor += len(gap_pcm) // 2

        full_pcm = b"".join(stream_parts)
        total_samples = len(full_pcm) // 2
        total_seconds = total_samples / SAMPLE_RATE

        partials_by_index: dict[int, list[tuple[float, Partial]]] = {}
        commits_with_time: list[tuple[float, Commit]] = []
        problems: list[Problem] = []
        end_event: list[End] = []
        t_start = now_fn()

        own_host = (
            callable(engine_factory)
            and live_session_cls is not None
            and issubclass(session_cls, live_session_cls)
        )
        use_virtual_driver = pace == 0 and clock is None and own_host
        controller: _VirtualClockController | None = None
        rt_timing: _RealtimeTimingRecorder | None = None
        bench_host: Any = None
        ranges: list[tuple[int, int, bool]] | None = None
        partials_without_time = 0
        session_engine: Any = engine_factory
        session_vad: Any = vad

        if use_virtual_driver:
            if session_vad is None:
                from local_voice_runtime.vad import select_vad

                session_vad = select_vad()
            frame_samples = int(getattr(session_vad, "frame_samples", _FRAME_SAMPLES))
            controller = _VirtualClockController(frame_samples=frame_samples)
            session_engine = bench_host = controller.make_host(engine_factory)
            session_vad = controller.wrap_vad(session_vad)
            ranges = controller.ranges
        elif own_host:
            ranges = []
            rt_timing = _RealtimeTimingRecorder(now_fn, t_start)
            session_engine = bench_host = _recording_host(engine_factory, ranges, rt_timing)

        endpoint_tail_s_ev = (
            0.0
            if opts.speculate_ms == 0
            else (opts.endpoint_ms - opts.speculate_ms) / 1000.0
        )

        def on_event(event: Event) -> None:
            nonlocal partials_without_time
            if isinstance(event, Problem):
                problems.append(event)
                if controller is not None:
                    controller.stop()
                return
            if isinstance(event, End):
                end_event.append(event)
                if controller is not None:
                    controller.stop()
                return
            if controller is not None:
                if isinstance(event, Partial):
                    done_t = controller.done_time(
                        event.start_sample, event.end_sample, False
                    )
                    if done_t is None:
                        partials_without_time += 1
                        return
                    partials_by_index.setdefault(event.index, []).append(
                        (done_t, event)
                    )
                elif isinstance(event, Commit):
                    if event.kind == "speech":
                        done_t = controller.done_time(
                            event.start_sample, event.end_sample, True
                        )
                        spec_t = event.end_sample / SAMPLE_RATE
                        if done_t is None:
                            done_t = spec_t
                        ep_t = (
                            spec_t
                            if event.forced
                            else min(total_seconds, spec_t + endpoint_tail_s_ev)
                        )
                        commits_with_time.append((max(ep_t, done_t), event))
                    else:
                        commits_with_time.append(
                            (event.end_sample / SAMPLE_RATE, event)
                        )
                return
            ts = now_fn() - t_start
            if isinstance(event, Partial):
                partials_by_index.setdefault(event.index, []).append((ts, event))
            elif isinstance(event, Commit):
                commits_with_time.append((ts, event))

        wall_start = time.perf_counter()
        finish_report: Any = None
        try:
            session = session_cls(
                session_engine,
                vad=session_vad,
                options=opts,
                recording_id=f"bench-{language}",
                on_event=on_event,
            )
            chunk_count = 0
            frame_bytes = (
                int(getattr(session_vad, "frame_samples", _FRAME_SAMPLES)) * 2
                if session_vad is not None
                else _FRAME_BYTES
            )
            frame_samples_cur = frame_bytes // 2
            for offset in range(0, len(full_pcm), frame_bytes):
                chunk = full_pcm[offset : offset + frame_bytes]
                chunk_count += 1
                if controller is not None:
                    next_t = (chunk_count * frame_samples_cur) / SAMPLE_RATE
                    if not controller.before_feed(next_t):
                        break
                elif pace == 1:
                    target_wall = (
                        t_start + (chunk_count * frame_samples_cur) / SAMPLE_RATE
                    )
                    remaining = target_wall - now_fn()
                    if remaining > 0:
                        time.sleep(remaining)
                accepted = session.feed(chunk, timeout=None)
                if not accepted:
                    if controller is not None:
                        controller.stop()
                    break
                if controller is not None:
                    controller.after_feed(chunk_count, len(chunk) == frame_bytes)
            if controller is not None:
                controller.finish_feeding()
            finish_report = session.finish()
        finally:
            if bench_host is not None:
                bench_host.close()
        wall_elapsed = time.perf_counter() - wall_start

        speech_commits = [(ts, c) for ts, c in commits_with_time if c.kind == "speech"]
        gap_commits = [c for _, c in commits_with_time if c.kind == "gap"]
        gap_samples = sum(c.end_sample - c.start_sample for c in gap_commits)

        if finish_report is not None and hasattr(finish_report, "state"):
            group_state = str(finish_report.state)
            confirmed_sample = int(getattr(finish_report, "confirmed_sample", 0))
            rep_problem = getattr(finish_report, "problem", None)
            if rep_problem is not None and rep_problem not in problems:
                problems.append(rep_problem)
            gap_count = int(getattr(finish_report, "gaps", len(gap_commits)))
        else:
            if end_event:
                group_state = end_event[-1].state
                confirmed_sample = (
                    max((c.end_sample for _, c in commits_with_time), default=0)
                    if group_state != "completed"
                    else end_event[-1].end_sample
                )
                gap_count = max(len(gap_commits), end_event[-1].gaps)
            elif problems:
                group_state = "recoverable" if problems[-1].recoverable else "failed"
                confirmed_sample = max(
                    (c.end_sample for _, c in commits_with_time), default=0
                )
                gap_count = len(gap_commits)
            else:
                group_state = "completed"
                confirmed_sample = total_samples
                gap_count = len(gap_commits)

        unconfirmed_samples = max(0, total_samples - confirmed_sample)
        missing_seconds = round((unconfirmed_samples + gap_samples) / SAMPLE_RATE, 3)

        full_ref = join_transcript(span["reference"] for span in clip_spans)
        full_hyp = join_transcript(c.text for _, c in speech_commits if c.text)

        raw_score = _score_tokens(
            _tokenize_raw(full_ref, language), _tokenize_raw(full_hyp, language)
        )
        norm_score = _score_tokens(
            _tokenize_normalized(full_ref, language),
            _tokenize_normalized(full_hyp, language),
        )

        # Per-utterance latency & stability metrics.
        first_partial_ms: list[float] = []
        first_any_partial_ms: list[float] = []
        prefix_errors: list[float] = []
        coverage = dict.fromkeys(
            (
                "utterances",  # With words in the final.
                "with_partial",  # At least one partial with text came before the final.
                "without_partial",  # None did. The time of the final does not stand in for it.
                "first_word_never_matched",  # They came, but none starts like the final: not in first_partial.
                "partials",
                "partials_after_final",
                "partials_without_time",
            ),
            0,
        )
        coverage["partials_without_time"] = partials_without_time
        coverage["partials"] = partials_without_time + sum(
            map(len, partials_by_index.values())
        )
        endpoint_final_ms: list[float] = []
        speech_end_final_ms: list[float] = []
        fp_detector_wait_ms: list[float] = []
        fp_queue_wait_ms: list[float] = []
        fp_engine_time_ms: list[float] = []
        fin_detector_wait_ms: list[float] = []
        fin_queue_wait_ms: list[float] = []
        fin_engine_time_ms: list[float] = []
        fin_endpoint_wait_ms: list[float] = []
        stable_utterances = 0
        stable_revised = 0
        timing_source: Any = controller if controller is not None else rt_timing

        pre_roll_samples = round(opts.pre_roll_ms * SAMPLE_RATE / 1000.0)
        stream_first_voiced = (
            _first_voiced_sample(full_pcm, vad=vad, max_sample=pre_roll_samples)
            if own_host
            else pre_roll_samples
        )
        endpoint_tail_s = (
            0.0
            if opts.speculate_ms == 0
            else (opts.endpoint_ms - opts.speculate_ms) / 1000.0
        )

        for commit_t, commit in speech_commits:
            if own_host and commit.start_sample == 0:
                # At sample 0 there is no pre-roll before the stream start; use actual first voiced sample.
                onset_s = min(commit.end_sample, stream_first_voiced) / SAMPLE_RATE
            else:
                onset_s = (
                    min(commit.end_sample, commit.start_sample + pre_roll_samples)
                    / SAMPLE_RATE
                )
            final_first = _first_token(commit.text, language)
            utter_partials = partials_by_index.get(commit.index, [])
            in_time = [
                (max(0.0, (p_time - onset_s) * 1000.0), p.stable + p.pending, p)
                for p_time, p in utter_partials
                if p_time <= commit_t
            ]
            coverage["partials_after_final"] += len(utter_partials) - len(in_time)
            if final_first is not None:
                previews = [(ms, text, p) for ms, text, p in in_time if text.strip()]
                coverage["utterances"] += 1
                coverage["with_partial" if previews else "without_partial"] += 1
                if previews:
                    first_any_partial_ms.append(previews[0][0])
                    matched_entry = next(
                        (
                            (ms, p)
                            for ms, text, p in previews
                            if _first_token(text, language) == final_first
                        ),
                        None,
                    )
                    if matched_entry is None:
                        coverage["first_word_never_matched"] += 1
                        bd_partial = previews[0][2]
                    else:
                        first_partial_ms.append(matched_entry[0])
                        bd_partial = matched_entry[1]
                    if timing_source is not None:
                        pt = timing_source.call_timing(
                            bd_partial.start_sample, bd_partial.end_sample, False
                        )
                        if pt is not None:
                            p_submit_t, _p_start_t, _p_done_t, p_queue_ms, p_eng_ms = pt
                            fp_detector_wait_ms.append(max(0.0, (p_submit_t - onset_s) * 1000.0))
                            fp_queue_wait_ms.append(p_queue_ms)
                            fp_engine_time_ms.append(p_eng_ms)
                final_tokens = _tokenize_normalized(commit.text, language)
                prefix_errors.extend(
                    prefix_error(_tokenize_normalized(text, language), final_tokens)
                    for _, text, _ in previews
                )

            # Endpoint: audio time when endpoint_ms of silence completed.
            if commit.forced:
                endpoint_s = commit.end_sample / SAMPLE_RATE
            else:
                endpoint_s = min(
                    total_seconds, commit.end_sample / SAMPLE_RATE + endpoint_tail_s
                )
            endpoint_final_ms.append(max(0.0, (commit_t - endpoint_s) * 1000.0))

            # Speech end: last voiced sample overlapping this utterance.
            overlapping = [
                span["last_voiced"]
                for span in clip_spans
                if span["start"] < commit.end_sample
                and span["end"] > commit.start_sample
            ]
            if overlapping:
                speech_end_s = min(commit.end_sample, max(overlapping)) / SAMPLE_RATE
            else:
                speech_end_s = max(
                    onset_s,
                    (commit.end_sample / SAMPLE_RATE) - (opts.speculate_ms / 1000.0),
                )
            speech_end_final_ms.append(max(0.0, (commit_t - speech_end_s) * 1000.0))

            if timing_source is not None:
                ft = timing_source.call_timing(commit.start_sample, commit.end_sample, True)
                if ft is not None:
                    f_submit_t, _f_start_t, f_done_t, f_queue_ms, f_eng_ms = ft
                    fin_detector_wait_ms.append(max(0.0, (f_submit_t - speech_end_s) * 1000.0))
                    fin_queue_wait_ms.append(f_queue_ms)
                    fin_engine_time_ms.append(f_eng_ms)
                    fin_endpoint_wait_ms.append(max(0.0, (commit_t - f_done_t) * 1000.0))

            had_stable = any(p.stable for _, p in utter_partials)
            if had_stable:
                stable_utterances += 1
                if commit.revised:
                    stable_revised += 1

        # Entity recall, embedded-word scoring, and category slices across clips.
        # Partition hypothesis tokens across clips via alignment so a single commit spanning
        # multiple clips (e.g. under ContinuousVad) is never double-counted per category.
        clip_raw_refs = [_tokenize_raw(span["reference"], language) for span in clip_spans]
        clip_norm_refs = [_tokenize_normalized(span["reference"], language) for span in clip_spans]
        any_multi_clip_commit = any(
            sum(1 for span in clip_spans if c.start_sample < span["end"] and c.end_sample > span["start"]) > 1
            for _, c in speech_commits
            if c.text
        )
        if any_multi_clip_commit and len(clip_spans) > 1:
            partitioned_raw_hyps = _partition_hyp_tokens_by_clips(
                clip_raw_refs, _tokenize_raw(full_hyp, language)
            )
            partitioned_norm_hyps = _partition_hyp_tokens_by_clips(
                clip_norm_refs, _tokenize_normalized(full_hyp, language)
            )
        else:
            partitioned_raw_hyps = None
            partitioned_norm_hyps = None

        entity_totals: dict[str, list[int]] = {}
        group_embedded_correct = 0
        group_embedded_total = 0
        group_category_buckets: dict[str, dict[str, Any]] = {}
        for clip_idx, span in enumerate(clip_spans):
            # Attribute speech commits overlapping this clip for per-clip entity recall.
            if partitioned_norm_hyps is not None:
                clip_raw_hyp = partitioned_raw_hyps[clip_idx]  # type: ignore[index]
                clip_norm_hyp = partitioned_norm_hyps[clip_idx]
                # Preserve original unnormalized tokens (e.g. 三点, 二十五, twenty five) for entity recall.
                clip_hyp = join_transcript(clip_raw_hyp)
            else:
                clip_hyp = join_transcript(
                    c.text
                    for _, c in speech_commits
                    if c.text
                    and c.start_sample < span["end"]
                    and c.end_sample > span["start"]
                )
                clip_raw_hyp = _tokenize_raw(clip_hyp, language)
                clip_norm_hyp = _tokenize_normalized(clip_hyp, language)

            for cat, labels in span["entities"].items():
                if not labels:
                    continue
                hits, total = entity_hits(labels, clip_hyp)
                bucket = entity_totals.setdefault(cat, [0, 0])
                bucket[0] += hits
                bucket[1] += total

            if language in ("zh-en", "mixed"):
                emb_c, emb_t = _score_embedded_words_clip(
                    span["reference"],
                    clip_hyp,
                    span["entities"].get("embedded_words"),
                )
                group_embedded_correct += emb_c
                group_embedded_total += emb_t

            if span["categories"]:
                c_raw = asdict(_score_tokens(clip_raw_refs[clip_idx], clip_raw_hyp))
                c_norm = asdict(_score_tokens(clip_norm_refs[clip_idx], clip_norm_hyp))
                for cat_name in span["categories"]:
                    for target_map in (group_category_buckets, all_category_buckets):
                        slot = target_map.setdefault(
                            cat_name, {"clips": 0, "languages": set(), "raw": [], "normalized": []}
                        )
                        slot["clips"] += 1
                        slot["languages"].add(language)
                        slot["raw"].append(c_raw)
                        slot["normalized"].append(c_norm)

        entity_recall = {
            cat: {
                "hits": hits,
                "total": total,
                "recall": round(hits / total, 6) if total else None,
            }
            for cat, (hits, total) in sorted(entity_totals.items())
        }

        group_by_category = {}
        for cat_name, slot in sorted(group_category_buckets.items()):
            agg_raw = _aggregate_error_rates(slot["raw"])
            agg_norm = _aggregate_error_rates(slot["normalized"])
            group_by_category[cat_name] = {
                "clips": slot["clips"],
                "raw": agg_raw,
                "normalized": agg_norm,
                "format_error_delta": round(agg_raw["rate"] - agg_norm["rate"], 6),
            }

        review_summary: dict[str, Any] | None = None
        if review_fn is not None and loaded_review_terms is not None:
            reviewer_obj, req_cls, validate_fn = review_fn
            reviewed_texts: list[str] = []
            group_applied_edits = 0
            for _, c in speech_commits:
                if not c.text:
                    continue
                outcome = validate_fn(
                    c.text,
                    reviewer_obj(req_cls(c.text)),
                    terms=loaded_review_terms,
                )
                reviewed_texts.append(outcome.text)
                group_applied_edits += len(outcome.edits)
            full_reviewed_hyp = join_transcript(reviewed_texts)
            ref_toks = _tokenize_normalized(full_ref, language)
            bef_toks = _tokenize_normalized(full_hyp, language)
            aft_toks = _tokenize_normalized(full_reviewed_hyp, language)
            rev_counts = _word_level_review_counts(ref_toks, bef_toks, aft_toks)
            after_score = _score_tokens(ref_toks, aft_toks)
            review_summary = _summarize_review_counts(
                rev_counts, group_applied_edits, norm_score.rate, after_score.rate
            )
            for k in pooled_review_counts:
                pooled_review_counts[k] += rev_counts[k]
            pooled_review_edits += group_applied_edits
            pooled_review_ref_tokens += len(ref_toks)
            pooled_review_before_err += rev_counts["errors_before"]
            pooled_review_after_err += rev_counts["errors_after"]

        metric_name = (
            "wer" if language == "en" else ("cer" if language == "zh" else "mer")
        )
        entry: dict[str, Any] = {
            "language": language,
            "device": device,
            "noise": noise,
            "model": model_label,
            "sample_origin": sample_origin,
            "state": group_state,
            "problems": [
                {
                    "code": p.code,
                    "detail": p.detail,
                    "recoverable": p.recoverable,
                }
                for p in problems
            ],
            "gaps": gap_count,
            "missing_seconds": missing_seconds,
            "clips": len(clip_spans),
            "utterances": len(speech_commits),
            "audio_seconds": round(total_seconds, 3),
            "wall_seconds": round(wall_elapsed, 4),
            "real_time_factor": round(wall_elapsed / total_seconds, 4)
            if total_seconds > 0
            else 0.0,
            "metric": metric_name,
            "raw": asdict(raw_score),
            "normalized": asdict(norm_score),
            "format_error_delta": round(raw_score.rate - norm_score.rate, 6),
            "script_mismatch": count_script_mismatch(full_ref, full_hyp),
            "latency_ms": {
                "first_partial": summarize_samples(first_partial_ms),
                "first_any_partial": summarize_samples(first_any_partial_ms),
                "endpoint_to_final": summarize_samples(endpoint_final_ms),
                "speech_end_to_final": summarize_samples(speech_end_final_ms),
                "breakdown": {
                    "first_partial": {
                        "detector_wait_ms": summarize_samples(fp_detector_wait_ms),
                        "queue_wait_ms": summarize_samples(fp_queue_wait_ms),
                        "engine_time_ms": summarize_samples(fp_engine_time_ms),
                    },
                    "final": {
                        "detector_wait_ms": summarize_samples(fin_detector_wait_ms),
                        "queue_wait_ms": summarize_samples(fin_queue_wait_ms),
                        "engine_time_ms": summarize_samples(fin_engine_time_ms),
                        "endpoint_wait_ms": summarize_samples(fin_endpoint_wait_ms),
                    },
                },
            },
            "partial_coverage": coverage,
            "partial_prefix_error": _summarize_prefix_errors(prefix_errors),
            "decode_audio": None if ranges is None else summarize_ranges(ranges),
            "stable_words_wrong": {
                "revised_utterances": stable_revised,
                "stable_utterances": stable_utterances,
                "rate": round(stable_revised / stable_utterances, 6)
                if stable_utterances
                else None,
            },
        }
        if language in ("zh-en", "mixed"):
            entry["embedded_words"] = _summarize_embedded(
                group_embedded_correct, group_embedded_total
            )
            pooled_embedded[0] += group_embedded_correct
            pooled_embedded[1] += group_embedded_total
        if entity_recall:
            entry["entity_recall"] = entity_recall
        if group_by_category:
            entry["by_category"] = group_by_category
        if review_summary is not None:
            entry["review"] = review_summary
        results.append(entry)
        group_ranges.append(ranges)
        pooled["first_partial"] += first_partial_ms
        pooled["first_any_partial"] += first_any_partial_ms
        pooled["endpoint_to_final"] += endpoint_final_ms
        pooled["speech_end_to_final"] += speech_end_final_ms
        pooled["prefix_errors"] += prefix_errors
        pooled_breakdown["first_partial"]["detector_wait_ms"] += fp_detector_wait_ms
        pooled_breakdown["first_partial"]["queue_wait_ms"] += fp_queue_wait_ms
        pooled_breakdown["first_partial"]["engine_time_ms"] += fp_engine_time_ms
        pooled_breakdown["final"]["detector_wait_ms"] += fin_detector_wait_ms
        pooled_breakdown["final"]["queue_wait_ms"] += fin_queue_wait_ms
        pooled_breakdown["final"]["engine_time_ms"] += fin_engine_time_ms
        pooled_breakdown["final"]["endpoint_wait_ms"] += fin_endpoint_wait_ms

    prefix_all = pooled.pop("prefix_errors")
    pooled_latency: dict[str, Any] = {
        name: summarize_samples(vals) for name, vals in pooled.items()
    }
    pooled_latency["breakdown"] = {
        phase: {comp: summarize_samples(vals) for comp, vals in parts.items()}
        for phase, parts in pooled_breakdown.items()
    }
    summary: dict[str, Any] = {
        "latency_ms": pooled_latency,
        "partial_coverage": _add_up([grp["partial_coverage"] for grp in results]),
        "partial_prefix_error": _summarize_prefix_errors(prefix_all),
        "decode_audio": _add_up([grp["decode_audio"] for grp in results]),
        "embedded_words": _summarize_embedded(pooled_embedded[0], pooled_embedded[1]),
    }
    if review_fn is not None:
        rate_b = (
            pooled_review_before_err / pooled_review_ref_tokens
            if pooled_review_ref_tokens > 0
            else 0.0
        )
        rate_a = (
            pooled_review_after_err / pooled_review_ref_tokens
            if pooled_review_ref_tokens > 0
            else 0.0
        )
        summary["review"] = _summarize_review_counts(
            pooled_review_counts, pooled_review_edits, rate_b, rate_a
        )
    if decode_ranges:
        for grp, ranges in zip(results, group_ranges):
            if ranges is not None:
                grp["decode_audio"]["ranges"] = [list(item) for item in ranges]

    by_language_type: dict[str, dict[str, Any]] = {}
    for bucket_name, langs in (
        ("single_language", ("en", "zh")),
        ("mixed_language", ("zh-en", "mixed")),
    ):
        bucket_groups = [g for g in results if g["language"] in langs]
        agg_raw = _aggregate_error_rates([g["raw"] for g in bucket_groups])
        agg_norm = _aggregate_error_rates([g["normalized"] for g in bucket_groups])
        present_langs = sorted({g["language"] for g in bucket_groups})
        bucket_entry: dict[str, Any] = {
            "groups": len(bucket_groups),
            "clips": sum(int(g["clips"]) for g in bucket_groups),
            "utterances": sum(int(g["utterances"]) for g in bucket_groups),
            "languages": present_langs,
            "raw": agg_raw,
            "normalized": agg_norm,
            "format_error_delta": round(agg_raw["rate"] - agg_norm["rate"], 6),
        }
        if len(present_langs) > 1:
            bucket_entry["unit_note"] = (
                "micro-averaged across language-native units (English words + Chinese characters)"
            )
        by_language_type[bucket_name] = bucket_entry

    by_category: dict[str, dict[str, Any]] = {}
    for cat_name, slot in sorted(all_category_buckets.items()):
        agg_raw = _aggregate_error_rates(slot["raw"])
        agg_norm = _aggregate_error_rates(slot["normalized"])
        cat_langs = sorted(slot["languages"])
        cat_entry: dict[str, Any] = {
            "clips": slot["clips"],
            "languages": cat_langs,
            "raw": agg_raw,
            "normalized": agg_norm,
            "format_error_delta": round(agg_raw["rate"] - agg_norm["rate"], 6),
        }
        if len(cat_langs) > 1:
            cat_entry["unit_note"] = (
                "micro-averaged across language-native units (English words + Chinese characters)"
            )
        by_category[cat_name] = cat_entry

    report_out: dict[str, Any] = {
        "normalizer": NORMALIZER,
        "tokenizer_version": TOKENIZER_VERSION,
        "manifest_sha256": manifest_sha256,
        "pace": pace,
        "clock_mode": "real-time" if pace == 1 else "virtual",
        "groups": results,
        "by_language_type": by_language_type,
        "by_category": by_category,
        "pooled": summary,
        "process_max_rss_kib": _max_rss_kib(),
    }
    return report_out


def _format_human(report: dict[str, Any]) -> str:
    lines = [
        f"clock_mode={report['clock_mode']} pace={report['pace']} normalizer={report['normalizer']} "
        f"tokenizer={report['tokenizer_version']} "
        f"max_rss_kib={report['process_max_rss_kib']}"
    ]
    for grp in report["groups"]:
        lat, seen, audio = (
            grp["latency_ms"],
            grp["partial_coverage"],
            grp["decode_audio"],
        )
        extra = ""
        if audio is not None:
            extra = f" | engine_audio_s={audio['sent_seconds']} repeated_s={audio['repeated_seconds']}"
        if grp.get("state") != "completed" or grp.get("problems") or grp.get("gaps"):
            codes = ",".join(p["code"] for p in grp.get("problems", [])) or "none"
            extra += (
                f" | state={grp.get('state')} problems={codes} "
                f"gaps={grp.get('gaps', 0)} missing_s={grp.get('missing_seconds', 0.0)}"
            )
        lines.append(
            f"{grp['language']} | {grp['model']} | {grp['noise']} | clips={grp['clips']} "
            f"| {grp['metric']} raw={grp['raw']['rate'] * 100:.2f}% norm={grp['normalized']['rate'] * 100:.2f}% "
            f"| rtf={grp['real_time_factor']:.3f} "
            f"| first_partial_med={lat['first_partial']['median']}ms "
            f"without_partial={seen['without_partial']}/{seen['utterances']} "
            f"| endpoint_final_med={lat['endpoint_to_final']['median']}ms "
            f"| speech_end_final_med={lat['speech_end_to_final']['median']}ms"
            f"{extra}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Live streaming ASR benchmark (accuracy, latency, stability; zero transcript leaks)."
    )
    parser.add_argument("manifest", type=Path, help="Path to manifest JSON file")
    parser.add_argument(
        "--engine",
        default="auto",
        help="Engine name (auto, qwen-mlx, faster-whisper, sherpa-onnx, pocketsphinx)",
    )
    parser.add_argument(
        "--model", default=None, help="Explicit model name or local path"
    )
    parser.add_argument(
        "--vad",
        default="auto",
        choices=("auto", "silero", "energy"),
        help="VAD backend",
    )
    parser.add_argument(
        "--pace",
        type=int,
        default=0,
        choices=(0, 1),
        help="0=virtual clock, 1=real-time 1x pacing",
    )
    parser.add_argument(
        "--partial-full-s",
        type=float,
        default=LiveOptions().partial_full_s,
        help="Length up to which a partial decodes the whole utterance (30: always)",
    )
    parser.add_argument(
        "--continuous",
        action="store_true",
        help="Hear speech in every frame, as in a recording without a pause",
    )
    parser.add_argument(
        "--decode-ranges",
        action="store_true",
        help="Add [start_sample, end_sample, final] of each engine request to the JSON report",
    )
    parser.add_argument(
        "--review-terms",
        type=Path,
        default=None,
        metavar="FILE",
        help="Optional review terms JSON file to score post-utterance review impact",
    )
    parser.add_argument(
        "--json", action="store_true", dest="as_json", help="Print JSON report"
    )
    args = parser.parse_args(argv)

    from local_voice_runtime.engines import select_engine
    from local_voice_runtime.vad import select_vad

    engine_factory = select_engine(args.engine, model=args.model)
    vad = ContinuousVad() if args.continuous else select_vad(args.vad)
    run_kwargs: dict[str, Any] = {
        "engine_factory": engine_factory,
        "vad": vad,
        "options": LiveOptions(partial_full_s=args.partial_full_s),
        "pace": args.pace,
        "decode_ranges": args.decode_ranges,
    }
    if args.review_terms is not None:
        run_kwargs["review_terms"] = args.review_terms
    report = run_live_manifest(args.manifest, **run_kwargs)
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_format_human(report))
    if any(grp.get("state") != "completed" for grp in report["groups"]):
        sys.exit(1)


if __name__ == "__main__":
    main()
