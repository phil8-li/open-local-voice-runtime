#!/usr/bin/env python3
"""Live streaming ASR benchmark: accuracy (raw & normalized), latency, and stability.

Usage:
    python bench_live.py MANIFEST.json [--engine auto] [--model M] [--vad auto] [--pace 0|1] [--json]

Reads the same manifest row format as ``bench_wer_cer.py --manifest``. Joins rows
of each (language, device, noise, model) group with 1 s of low noise into one
stream and runs a live session. Never prints or logs a reference, hypothesis, or
file name.
"""

from __future__ import annotations

import argparse
from dataclasses import asdict
import json
import math
from pathlib import Path
import random
import re
import resource
import struct
import sys
import time
from typing import Any, Callable, Iterable, Sequence
import unicodedata

from bench_wer_cer import (
    ErrorRateResult,
    align_edit_ops,
    entity_hits,
    normalize_chinese_chars,
    normalize_english_words,
    normalize_mixed_tokens,
)
from local_voice import InvalidAudioError, SAMPLE_RATE, iter_wav_pcm
from local_voice_runtime.contracts import (
    Commit,
    Event,
    LiveOptions,
    Partial,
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

_EN_SMALL: dict[str, int] = {
    "zero": 0,
    "oh": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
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
_EN_SCALES: dict[str, int] = {
    "hundred": 100,
    "thousand": 1000,
    "million": 1_000_000,
    "billion": 1_000_000_000,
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
_ZH_NUM_RE = re.compile(
    r"[零〇一二两兩三四五六七八九十百千万萬亿億]+(?:[点點][零〇一二三四五六七八九]+)?"
)


def _parse_zh_int(token: str) -> int | None:
    if not token:
        return None
    # Pure digit sequence (e.g. "二零二四" -> 2024)
    if all(ch in _ZH_DIGITS for ch in token):
        if len(token) == 1:
            return _ZH_DIGITS[token]
        return int("".join(str(_ZH_DIGITS[ch]) for ch in token))
    total = 0
    section = 0
    number = 0
    has_num = False
    for ch in token:
        if ch in _ZH_DIGITS:
            number = _ZH_DIGITS[ch]
            has_num = True
        elif ch in _ZH_UNITS:
            unit = _ZH_UNITS[ch]
            if not has_num:
                number = 1
            section += number * unit
            number = 0
            has_num = False
        elif ch in _ZH_BIG_UNITS:
            unit = _ZH_BIG_UNITS[ch]
            section += number
            if section == 0:
                section = 1
            total += section * unit
            section = 0
            number = 0
            has_num = False
        else:
            return None
    return total + section + number


def _replace_zh_numbers(text: str) -> str:
    # Handle percentages first: 百分之五十 -> 50%, 百分之3.5 -> 3.5%
    def _pct_sub(match: re.Match[str]) -> str:
        raw = match.group(1)
        if re.fullmatch(r"\d+(?:\.\d+)?", raw):
            return f"{raw}%"
        converted = _replace_zh_number_match(raw)
        return f"{converted}%"

    text = re.sub(
        r"百分之([零〇一二两兩三四五六七八九十百千万萬亿億]+(?:[点點][零〇一二三四五六七八九]+)?|\d+(?:\.\d+)?)",
        _pct_sub,
        text,
    )

    def _num_sub(match: re.Match[str]) -> str:
        raw = match.group(0)
        # Keep single idiomatic "一" / "两" only when surrounded by non-numeric prose?
        # Normalize multi-char numerals and standalone numerals consistently for ref and hyp.
        return _replace_zh_number_match(raw)

    text = _ZH_NUM_RE.sub(_num_sub, text)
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
        frac_digits = "".join(
            str(_ZH_DIGITS[ch]) for ch in frac_part if ch in _ZH_DIGITS
        )
        return f"{parsed}.{frac_digits}" if frac_digits else str(parsed)
    parsed = _parse_zh_int(raw)
    return str(parsed) if parsed is not None else raw


def _parse_en_number_words(words: Sequence[str]) -> int | None:
    if not words:
        return None
    total = 0
    current = 0
    seen = False
    for word in words:
        if word == "and":
            if not seen:
                return None
            continue
        if word in _EN_SMALL:
            current += _EN_SMALL[word]
            seen = True
        elif word in _EN_TENS:
            current += _EN_TENS[word]
            seen = True
        elif word == "hundred":
            current = (current or 1) * 100
            seen = True
        elif word in _EN_SCALES:
            scale = _EN_SCALES[word]
            total += (current or 1) * scale
            current = 0
            seen = True
        else:
            return None
    return total + current if seen else None


def _replace_en_numbers(text: str) -> str:
    # Split hyphenated number words like "twenty-one" -> "twenty one"
    text = re.sub(
        r"\b("
        + "|".join(sorted(_EN_TENS))
        + r")-("
        + "|".join(sorted(_EN_SMALL))
        + r")\b",
        r"\1 \2",
        text,
        flags=re.IGNORECASE,
    )
    tokens = re.findall(r"[A-Za-z0-9'.]+|[^A-Za-z0-9'.]+", text)
    out: list[str] = []
    i = 0
    while i < len(tokens):
        low = tokens[i].lower()
        if low in _EN_NUM_WORDS:
            run_words = [low]
            end = i + 1
            j = i + 1
            while j + 1 < len(tokens) and tokens[j].isspace():
                nxt = tokens[j + 1].lower()
                if nxt in _EN_NUM_WORDS or (
                    nxt == "and"
                    and j + 3 < len(tokens)
                    and tokens[j + 3].lower() in _EN_NUM_WORDS
                ):
                    run_words.append(nxt)
                    end = j + 2
                    j += 2
                else:
                    break
            # Avoid turning standalone "oh" into 0 unless paired with other number words
            if run_words == ["oh"]:
                out.append(tokens[i])
                i += 1
                continue
            val = _parse_en_number_words(run_words)
            if val is not None:
                # Handle "three point five"
                if (
                    end + 3 < len(tokens)
                    and tokens[end].isspace()
                    and tokens[end + 1].lower() == "point"
                    and tokens[end + 2].isspace()
                    and tokens[end + 3].lower() in _EN_SMALL
                ):
                    frac: list[str] = []
                    k = end + 3
                    while (
                        k < len(tokens)
                        and tokens[k].lower() in _EN_SMALL
                        and _EN_SMALL[tokens[k].lower()] < 10
                    ):
                        frac.append(str(_EN_SMALL[tokens[k].lower()]))
                        end = k + 1
                        if k + 2 < len(tokens) and tokens[k + 1].isspace():
                            k += 2
                        else:
                            break
                    out.append(f"{val}.{''.join(frac)}")
                else:
                    out.append(str(val))
                i = end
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
    if language == "zh":
        return normalize_chinese_chars(norm)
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


def _last_voiced_sample(pcm: bytes, threshold_ratio: float = 0.02) -> int:
    """Return the sample offset of the last active frame within a clip."""
    n_samples = len(pcm) // 2
    if n_samples == 0:
        return 0
    if sys.byteorder == "little":
        view = memoryview(pcm).cast("h")
        peak = max((abs(s) for s in view), default=0)
        if peak == 0:
            return n_samples
        cutoff = max(1, int(peak * threshold_ratio))
        for idx in range(n_samples - 1, -1, -1):
            if abs(view[idx]) >= cutoff:
                return idx + 1
        return n_samples
    unpacked = [s for (s,) in struct.iter_unpack("<h", pcm)]
    peak = max((abs(s) for s in unpacked), default=0)
    if peak == 0:
        return n_samples
    cutoff = max(1, int(peak * threshold_ratio))
    for idx in range(n_samples - 1, -1, -1):
        if abs(unpacked[idx]) >= cutoff:
            return idx + 1
    return n_samples


def _max_rss_kib() -> int:
    usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return usage // 1024
    return usage


def _extract_entity_labels(row: dict[str, Any]) -> dict[str, list[str]]:
    categories = ("numbers", "currency", "dates", "negation", "names", "acronyms")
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


def run_live_manifest(
    manifest_path: Path,
    *,
    engine_factory: Any = None,
    vad: Any = None,
    options: LiveOptions | None = None,
    pace: int = 0,
    session_cls: type[Any] | None = None,
    clock: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Run live streaming evaluation over a manifest, returning grouped aggregates only."""
    if pace not in (0, 1):
        raise ValueError("Expected pace to be 0 (virtual clock) or 1 (real-time)")

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except OSError:
        raise OSError("Failed to read manifest file") from None
    try:
        rows = _validate_manifest(json.loads(raw_text))
    except ValueError as exc:
        raise ValueError(str(exc)) from None

    if session_cls is None:
        from local_voice_runtime.live import LiveSession

        session_cls = LiveSession

    opts = options or LiveOptions()
    group_fields = ("language", "device", "noise", "model")

    grouped: dict[tuple[str, ...], list[tuple[int, dict[str, Any]]]] = {}
    for idx, row in enumerate(rows):
        origin = row.get("sample_origin") or "unspecified"
        key = (*(row[k] for k in group_fields), str(origin))
        grouped.setdefault(key, []).append((idx, row))

    now_fn = clock or time.perf_counter
    results: list[dict[str, Any]] = []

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
            last_voiced = cursor + _last_voiced_sample(clip_pcm)
            clip_spans.append(
                {
                    "start": cursor,
                    "end": cursor + clip_samples,
                    "last_voiced": last_voiced,
                    "reference": row["reference"],
                    "entities": _extract_entity_labels(row),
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
        t_start = now_fn()

        use_virtual_timing = pace == 0 and clock is None and callable(engine_factory)
        call_durations: dict[tuple[int, int, bool], float] = {}
        virtual_free = [0.0]

        def _wrap_factory(base_factory: Callable[[], Any]) -> Callable[[], Any]:
            def _make() -> Any:
                inner = base_factory()

                class _TimedEngine:
                    info = inner.info

                    def run(self, request: Any) -> Any:
                        t0 = time.perf_counter()
                        res = inner.run(request)
                        dt = time.perf_counter() - t0
                        key = (
                            request.start_sample,
                            request.start_sample + len(request.pcm) // 2,
                            bool(request.final),
                        )
                        call_durations[key] = dt
                        return res

                    def close(self) -> None:
                        inner.close()

                return _TimedEngine()

            return _make

        session_engine = (
            _wrap_factory(engine_factory) if use_virtual_timing else engine_factory
        )
        endpoint_tail_s_ev = (
            0.0
            if opts.speculate_ms == 0
            else (opts.endpoint_ms - opts.speculate_ms) / 1000.0
        )

        def on_event(event: Event) -> None:
            if use_virtual_timing:
                if isinstance(event, Partial):
                    dt = call_durations.get(
                        (event.start_sample, event.end_sample, False), 0.0
                    )
                    audio_t = event.end_sample / SAMPLE_RATE
                    done_t = max(audio_t, virtual_free[0]) + dt
                    virtual_free[0] = done_t
                    partials_by_index.setdefault(event.index, []).append(
                        (done_t, event)
                    )
                elif isinstance(event, Commit):
                    if event.kind == "speech":
                        dt = call_durations.get(
                            (event.start_sample, event.end_sample, True), 0.0
                        )
                        spec_t = event.end_sample / SAMPLE_RATE
                        done_t = max(spec_t, virtual_free[0]) + dt
                        virtual_free[0] = done_t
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
        session = session_cls(
            session_engine,
            vad=vad,
            options=opts,
            recording_id=f"bench-{language}",
            on_event=on_event,
        )
        chunk_count = 0
        for offset in range(0, len(full_pcm), _FRAME_BYTES):
            chunk = full_pcm[offset : offset + _FRAME_BYTES]
            chunk_count += 1
            if pace == 1:
                target_wall = t_start + (chunk_count * _FRAME_SAMPLES) / SAMPLE_RATE
                remaining = target_wall - now_fn()
                if remaining > 0:
                    time.sleep(remaining)
            session.feed(chunk, timeout=None)
        session.finish()
        wall_elapsed = time.perf_counter() - wall_start

        speech_commits = [(ts, c) for ts, c in commits_with_time if c.kind == "speech"]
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
        endpoint_final_ms: list[float] = []
        speech_end_final_ms: list[float] = []
        stable_utterances = 0
        stable_revised = 0

        pre_roll_samples = round(opts.pre_roll_ms * SAMPLE_RATE / 1000.0)
        endpoint_tail_s = (
            0.0
            if opts.speculate_ms == 0
            else (opts.endpoint_ms - opts.speculate_ms) / 1000.0
        )

        for commit_t, commit in speech_commits:
            onset_s = (
                min(commit.end_sample, commit.start_sample + pre_roll_samples)
                / SAMPLE_RATE
            )
            final_first = _first_token(commit.text, language)
            utter_partials = partials_by_index.get(commit.index, [])
            if final_first is not None:
                for p_time, partial in utter_partials:
                    if (
                        p_time <= commit_t
                        and _first_token(partial.stable + partial.pending, language)
                        == final_first
                    ):
                        first_partial_ms.append(max(0.0, (p_time - onset_s) * 1000.0))
                        break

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

            had_stable = any(p.stable for _, p in utter_partials)
            if had_stable:
                stable_utterances += 1
                if commit.revised:
                    stable_revised += 1

        # Entity recall across all clips in the group.
        entity_totals: dict[str, list[int]] = {}
        for span in clip_spans:
            # Attribute speech commits overlapping this clip for per-clip entity recall.
            clip_hyp = join_transcript(
                c.text
                for _, c in speech_commits
                if c.text
                and c.start_sample < span["end"]
                and c.end_sample > span["start"]
            )
            for cat, labels in span["entities"].items():
                if not labels:
                    continue
                hits, total = entity_hits(labels, clip_hyp)
                bucket = entity_totals.setdefault(cat, [0, 0])
                bucket[0] += hits
                bucket[1] += total

        entity_recall = {
            cat: {
                "hits": hits,
                "total": total,
                "recall": round(hits / total, 6) if total else None,
            }
            for cat, (hits, total) in sorted(entity_totals.items())
        }

        metric_name = (
            "wer" if language == "en" else ("cer" if language == "zh" else "mer")
        )
        entry: dict[str, Any] = {
            "language": language,
            "device": device,
            "noise": noise,
            "model": model_label,
            "sample_origin": sample_origin,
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
                "endpoint_to_final": summarize_samples(endpoint_final_ms),
                "speech_end_to_final": summarize_samples(speech_end_final_ms),
            },
            "stable_words_wrong": {
                "revised_utterances": stable_revised,
                "stable_utterances": stable_utterances,
                "rate": round(stable_revised / stable_utterances, 6)
                if stable_utterances
                else 0.0,
            },
        }
        if entity_recall:
            entry["entity_recall"] = entity_recall
        results.append(entry)

    return {
        "normalizer": NORMALIZER,
        "pace": pace,
        "clock_mode": "real-time" if pace == 1 else "virtual",
        "groups": results,
        "process_max_rss_kib": _max_rss_kib(),
    }


def _format_human(report: dict[str, Any]) -> str:
    lines = [
        f"clock_mode={report['clock_mode']} pace={report['pace']} normalizer={report['normalizer']} "
        f"max_rss_kib={report['process_max_rss_kib']}"
    ]
    for grp in report["groups"]:
        lat = grp["latency_ms"]
        lines.append(
            f"{grp['language']} | {grp['model']} | {grp['noise']} | clips={grp['clips']} "
            f"| {grp['metric']} raw={grp['raw']['rate'] * 100:.2f}% norm={grp['normalized']['rate'] * 100:.2f}% "
            f"| rtf={grp['real_time_factor']:.3f} "
            f"| first_partial_med={lat['first_partial']['median']}ms "
            f"| endpoint_final_med={lat['endpoint_to_final']['median']}ms "
            f"| speech_end_final_med={lat['speech_end_to_final']['median']}ms"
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
        help="Engine name (auto, qwen-mlx, faster-whisper, pocketsphinx)",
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
        "--json", action="store_true", dest="as_json", help="Print JSON report"
    )
    args = parser.parse_args(argv)

    from local_voice_runtime.engines import select_engine
    from local_voice_runtime.vad import select_vad

    engine_factory = select_engine(args.engine, model=args.model)
    vad = select_vad(args.vad)
    report = run_live_manifest(
        args.manifest,
        engine_factory=engine_factory,
        vad=vad,
        pace=args.pace,
    )
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(_format_human(report))


if __name__ == "__main__":
    main()
