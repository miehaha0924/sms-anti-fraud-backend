import os

base = 'D:/research/program/pyproject/fraud_sms_combine/sms-anti-fraud-backend'

files = {
    'config/rule_config.yaml': '''# ── 单条短信规则评分 ──────────────────────────────────
sms:
  domain_blacklist_score: 3.0
  url_blacklist_score: 3.0
  phone_blacklist_score: 2.0
  url_score: 1.5
  url_obfuscation_score: 2.0
  repeat_high_threshold: 50
  repeat_high_score: 2.0
  repeat_low_threshold: 10
  repeat_low_score: 1.0
  spam_threshold: 4.0
  uncertain_threshold: 1.5
  score_ceiling: 6.0
  safety_markers:
    - "请警惕诈骗"
    - "谨防诈骗"
    - "防范诈骗"
    - "不要向陌生账户转账"

caller:
  volume_high_threshold: 100
  volume_high_score: 2.0
  volume_low_threshold: 30
  volume_low_score: 1.0
  dup_ratio_high: 0.9
  dup_ratio_high_score: 2.5
  dup_ratio_low: 0.7
  dup_ratio_low_score: 1.5
  unique_content_max: 3
  unique_content_min_total: 20
  unique_content_score: 2.0
  spam_ratio_high: 0.8
  spam_ratio_high_score: 2.0
  spam_ratio_low: 0.5
  spam_ratio_low_score: 1.0
  peak_5m_threshold: 10
  peak_5m_score: 3.0
  shared_url_caller_threshold: 2
  shared_url_score: 1.0
  notification_spam_ratio_max: 0.2
  geo_min_coverage: 0.5
  geo_min_sample: 10
  geo_province_spread_threshold: 8
  geo_city_entropy_threshold: 0.6
  geo_dispersion_score: 1.5
  geo_prefix_sweep_ratio: 0.6
  geo_prefix_sweep_min_sample: 30
  geo_prefix_sweep_score: 1.5
  geo_cross_region_max_same_province: 0.2
  geo_cross_region_score: 0.5
  geo_mvno_score: 0.5
  geo_locality_city_ratio: 0.8
  geo_locality_min_coverage: 0.7
  geo_locality_relief: 1.5
  spam_threshold: 4.0
  uncertain_threshold: 2.0
  score_ceiling: 6.0

enums:
  sms_labels: ["spam", "normal", "uncertain"]
  caller_labels: ["spam_sender", "normal_sender", "uncertain"]
  caller_risk_levels: ["low", "medium", "high"]
  categories: ["色情低俗", "赌博博彩", "非法服务与违禁品", "广告营销", "诱导加好友/引流", "仿冒身份", "利益诱导", "情感交友诱导", "威胁恐吓", "骚扰催收", "辱骂攻击", "正常信息"]
''',

    'config/llm_config.yaml': '''api_base: "http://120.245.159.46:10003/v1"
api_key: ""
model: "google/gemma-4-26B-A4B-it"
timeout: 120
concurrency: 20
max_retries: 0
temperature: 0
sms_max_tokens: 2048
caller_max_tokens: 2048
sms_attempts: 2
caller_attempts: 3
fallback_attempts: 2
sms_similar_top_n: 10
sms_content_limit: 2000
caller_top_n: 20
caller_content_limit: 2000
caller_geo_min_coverage: 0.5
caller_geo_min_sample: 3
system_prompt: "你是中文短信风控分类器。请根据提供的原始上下文独立研判，只输出一个 JSON 对象，不要输出 Markdown 或其他格式。信息确实不足时，短信级选择 uncertain，号码级选择 medium。"
rule_candidate_max_tokens: 512
rule_candidate_attempts: 2
rule_candidate_repair_attempts: 2
rule_candidate_max_groups_per_day: 20
''',

    'config/prompts/sms_judge.txt': '''判断以下短信是否为涉诈/垃圾短信。

分类标签(label)只能是以下之一：spam、normal、uncertain
类别(category)只能是以下之一：色情低俗、赌博博彩、非法服务与违禁品、广告营销、诱导加好友/引流、仿冒身份、利益诱导、情感交友诱导、威胁恐吓、骚扰催收、辱骂攻击、正常信息

## 短信原文
{content}

## 客观上下文
- 主叫号码: {caller}
- 内容中提取到的号码: {phone_list}
- 内容中提取到的域名: {domain_list}
- 首个 URL/域名: {url_or_domain}
- URL/域名规范化变体: {url_or_domain_variants}
- URL 是否伪装: {url_is_obfuscated}，伪装类型: {url_obfuscation_type}
- 黑名单命中: 主叫={caller_blacklist}, 号码={phone_blacklist}, 域名={domain_blacklist}, URL={url_blacklist}
- 当日相同内容出现次数: {same_content_count}
- 当日相似短信真实出现次数: {similar_content_count}

## 相似短信原文
{similar_contents}

## 输出要求
只输出一个 JSON 对象，不要输出任何其他内容。
label 只能填 spam、normal、uncertain 之一；category 只能填 色情低俗、赌博博彩、非法服务与违禁品、广告营销、诱导加好友/引流、仿冒身份、利益诱导、情感交友诱导、威胁恐吓、骚扰催收、辱骂攻击、正常信息 之一。
请直接根据短信语义和上下文判断；有明确意图时选择 spam 或 normal，不要过度使用 uncertain。相似短信仅用于辅助理解，不应因存在相似文本就直接判为 spam。
涉黄、博彩、违禁品、明确威胁辱骂等明显垃圾内容可按单条短信直接判 spam；快递、物流、账单、验证码、官方通知等正常信息词，需结合仿冒话术、链接、黑名单、重复发送或引流证据再判 spam。

## 示例输出
{{"label":"spam","category":"骚扰催收","confidence":0.85,"reason":"短信含本金结清等催收话术，主叫重复发送同类内容"}}
{{"label":"normal","category":"正常信息","confidence":0.92,"reason":"物流到达通知，内容为正常快递签收提醒"}}
{{"label":"uncertain","category":"正常信息","confidence":0.40,"reason":"短信内容过短，无法判断具体意图"}}
''',

    'config/prompts/sms_judge_fallback.txt': '''请重新判断以下短信。直接结合原文和相似短信语义给出结果。

分类标签(label)只能是以下之一：spam、normal、uncertain
类别(category)只能是以下之一：色情低俗、赌博博彩、非法服务与违禁品、广告营销、诱导加好友/引流、仿冒身份、利益诱导、情感交友诱导、威胁恐吓、骚扰催收、辱骂攻击、正常信息

## 短信原文
{content}

## 相似短信原文
{similar_contents}

## 输出要求
只输出一个 JSON 对象。有明确意图时选择 spam 或 normal，仅在信息确实不足时选择 uncertain。
涉黄、博彩、违禁品、明确威胁辱骂等明显垃圾内容可按单条短信直接判 spam；快递、物流、账单、验证码、官方通知等正常信息词，需结合仿冒话术、链接、黑名单、重复发送或引流证据再判 spam。

## 示例输出
{{"label":"spam","category":"骚扰催收","confidence":0.70,"reason":"短信使用施压还款和协商结清话术"}}
{{"label":"uncertain","category":"正常信息","confidence":0.35,"reason":"证据不足，无法确定"}}
''',

    'config/prompts/caller_judge.txt': '''根据该号码的当日行为画像，判断是否为涉诈/垃圾短信发送者。

风险级别(risk_level)只能是以下之一：low、medium、high
类别(category)只能是以下之一：色情低俗、赌博博彩、非法服务与违禁品、广告营销、诱导加好友/引流、仿冒身份、利益诱导、情感交友诱导、威胁恐吓、骚扰催收、辱骂攻击、正常信息

## 号码画像
- 号码: {caller}
- 当日发送: {sms_total} 条，不同内容: {unique_content} 种
- 内容重复率: {dup_ratio}，最高频内容占比: {top_content_ratio}
- SimHash 相似内容簇: {similar_content_clusters} 个，相似重复率: {similar_dup_ratio}，最大相似簇占比: {top_similar_content_ratio}
- 触达被叫人数: {callee_count}，被叫去重占比: {unique_callee_ratio}
- 5分钟峰值发送量: {peak_5m}
- 伪装 URL 短信数/占比: {obfuscated_url_count}/{obfuscated_url_ratio}
- 同一 URL/域名最大共享: {shared_url_sms_count} 条短信、{shared_url_caller_count} 个主叫{geo_section}

## 代表性短信（SimHash 相似簇 Top {top_n}，按簇总出现次数降序）
{top_contents}

## 输出要求
只输出一个 JSON 对象，不要输出任何其他内容。
risk_level 只能填 low、medium、high 之一；category 只能填 色情低俗、赌博博彩、非法服务与违禁品、广告营销、诱导加好友/引流、仿冒身份、利益诱导、情感交友诱导、威胁恐吓、骚扰催收、辱骂攻击、正常信息 之一。
请独立根据原始行为统计和代表性短信直接给出结论，不参考任何外部预判。
low 表示正常业务或没有实质风险信号；medium 表示存在可疑信号但证据不足、相互矛盾或需要人工核实；high 表示内容风险明确且行为或实体信号能够印证。
信息不足、证据冲突或只能确认"可疑"时必须输出 medium，不得强行输出 high。
涉黄、博彩、违禁品、明确威胁辱骂等明显垃圾内容可作为 high 的重要依据；快递、物流、账单、验证码、运营商/银行/政务/公共服务通知等官号常见业务，即使发送量大、内容重复率高，也不能仅凭群发行为判为 medium 或 high。
短信中自称官方不等于真实官号；出现仿冒身份、异常链接、诱导转账、索取验证码或引导添加私人账号等信号时仍需按实际证据研判。{geo_guidance}

## 示例输出
{{"risk_level":"high","category":"骚扰催收","confidence":0.92,"reason":"日发406条仅7种内容，98%为催收话术，典型群发催收号码"}}
{{"risk_level":"low","category":"正常信息","confidence":0.88,"reason":"高频但内容为物流签收通知，无风险语义"}}
{{"risk_level":"medium","category":"正常信息","confidence":0.45,"reason":"存在可疑行为但证据不足，需要人工核实"}}
''',

    'config/prompts/rule_candidate.txt': '''你是垃圾短信关键词规则工程师。以下是规则漏判（rule_miss）的真实短信样本：规则引擎未判定为垃圾，但人工/大模型研判认为该号码属于垃圾发送者。请基于样本内容，提炼一条可以补充到关键词规则库、且尽量不误伤正常短信的多词规则。

## 规则表达式格式（必须严格遵守）
expression := segment ("&" segment)*
segment    := "(" word ("|" word)* ")" | word
- "&" 表示"分组之间必须同时出现"（AND）
- 括号内用 "|" 分隔的词表示"组内任一词出现即可"（OR），例如同义词或谐音变体
- 只有一个词的分组可以不加括号
- 禁止出现空分组、空词、嵌套括号
- 表达式总长度不超过 {max_length} 个字符，最多 {max_groups} 个 AND 分组，每个分组最多 {max_alternatives} 个 OR 词

## 参考类别
{categories}

## 漏判样本（同一号码当日代表性短信）
{sample_contents}

## 参考类别判断
{category_hint}

## 输出要求
只输出一个 JSON 对象，不要输出任何其他内容，字段如下：
- category: 从"参考类别"中选择一个最匹配的类别
- keyword: 严格符合上述表达式格式的多词规则字符串
- weight: 0.5 到 4.0 之间的浮点数，表示命中后的风险加分
- reason: 一句话说明为什么这条规则能刻画该样本且不易误伤正常短信

## 示例输出
{{"category":"非法服务与违禁品","keyword":"(查開|查驗|可抵|抵扣)&(增值税|专用发票)","weight":3.0,"reason":"代开发票类文案常见谐音变体，两组同时出现风险较高"}}
{{"category":"骚扰催收","keyword":"(本金|欠款)&(结清|减免|分期)","weight":2.0,"reason":"催收话术常见搭配，单独出现本金或结清误伤率较高，组合出现更可信"}}
''',

    'config/prompts/rule_candidate_repair.txt': '''你上一次生成的候选关键词规则格式不合法，请修复后重新输出。

## 规则表达式格式（必须严格遵守）
expression := segment ("&" segment)*
segment    := "(" word ("|" word)* ")" | word
- "&" 表示"分组之间必须同时出现"（AND）
- 括号内用 "|" 分隔的词表示"组内任一词出现即可"（OR）
- 只有一个词的分组可以不加括号
- 禁止出现空分组、空词、嵌套括号
- 表达式总长度不超过 {max_length} 个字符，最多 {max_groups} 个 AND 分组，每个分组最多 {max_alternatives} 个 OR 词

## 参考类别
{categories}

## 漏判样本（同一号码当日代表性短信）
{sample_contents}

## 你上一次的输出（不合法）
{previous_payload}

## 格式校验报错信息
{error_message}

## 输出要求
只输出一个修复后的 JSON 对象，不要输出任何其他内容，字段与上一次相同：category、keyword、weight、reason。
keyword 必须严格符合上述表达式格式，修复时优先保留原有的语义意图，只调整格式错误的部分。

## 示例输出
{{"category":"非法服务与违禁品","keyword":"(查開|查驗|可抵|抵扣)&(增值税|专用发票)","weight":3.0,"reason":"修复括号未闭合问题"}}
''',
}

for path, content in files.items():
    full = os.path.join(base, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, 'w', encoding='utf-8') as f:
        f.write(content)
    print(f'Written: {path}')

# File 8: keywords_seed.yaml
keywords_seed = '''# 关键词种子库 - 用于初始化规则引擎
# 格式: category, keyword, weight
# weight 说明:
#   色情低俗/赌博博彩/非法服务与违禁品/仿冒身份/威胁恐吓/辱骂攻击 -> 3.0~4.0
#   诱导加好友/引流/广告营销/利益诱导/情感交友诱导/骚扰催收 -> 1.5~3.0
#   正常信息 -> 0.0

keywords:
  - category: 色情低俗
    weight: 3.5
    keyword: (裸聊|裸贷|裸视|裸身|私密照|私密视频)
  - category: 色情低俗
    weight: 3.5
    keyword: (上门服务|特殊服务|全套服务|外围|陪玩|陪聊)
  - category: 色情低俗
    weight: 3.0
    keyword: (约炮|同城约|一夜情|约少妇|约学生)
  - category: 色情低俗
    weight: 3.5
    keyword: (破解锁|监控破解|查开房|查户籍|查通话)
  - category: 色情低俗
    weight: 3.0
    keyword: (黄色直播|激情直播|成人视频|午夜场)
  - category: 色情低俗
    weight: 3.0
    keyword: (出售迷药|迷幻药|听话水|迷奸药)
  - category: 色情低俗
    weight: 2.5
    keyword: (小姐|技师|空姐|学生妹|兼职女)
  - category: 色情低俗
    weight: 2.5
    keyword: (视频试看|试看体验|扫码看片|成人影片)

  - category: 赌博博彩
    weight: 4.0
    keyword: (时时彩|北京赛车|幸运28|PC蛋蛋)
  - category: 赌博博彩
    weight: 4.0
    keyword: (博彩|赌场|投注|下注|开奖)
  - category: 赌博博彩
    weight: 3.5
    keyword: (葡京|永利|威尼斯|皇冠|沙巴)
  - category: 赌博博彩
    weight: 3.5
    keyword: (买码|特码|码报|码仙|码神)
  - category: 赌博博彩
    weight: 3.5
    keyword: (棋牌|炸金花|斗牛|牛牛|三公)
  - category: 赌博博彩
    weight: 3.0
    keyword: (网络赌博|线上博彩|手机下注|APP投注)
  - category: 赌博博彩
    weight: 3.0
    keyword: (私彩|私庄|庄家|代理|返水)
  - category: 赌博博彩
    weight: 3.0
    keyword: (稳赢|包赢|内幕|计划群|导师带)
  - category: 赌博博彩
    weight: 3.5
    keyword: (赌资|充值送|首充|彩金|加微)

  - category: 非法服务与违禁品
    weight: 4.0
    keyword: (查開|查驗|可抵|抵扣)&(增值税|专用发票)
  - category: 非法服务与违禁品
    weight: 3.5
    keyword: (代办驾照|免考驾照|买驾照|驾照处理)
  - category: 非法服务与违禁品
    weight: 3.5
    keyword: (代办身份证|办假证|假学历|办户口)
  - category: 非法服务与违禁品
    weight: 4.0
    keyword: (黑客|破解|入侵|查人|定位找人)
  - category: 非法服务与违禁品
    weight: 3.5
    keyword: (监听软件|监听器|窃听|GPS定位)
  - category: 非法服务与违禁品
    weight: 3.5
    keyword: (枪支|仿真枪|气枪|猎枪|子弹)
  - category: 非法服务与违禁品
    weight: 3.0
    keyword: (迷药|迷烟|迷魂|拍肩|迷倒)
  - category: 非法服务与违禁品
    weight: 3.5
    keyword: (银行卡|对公户|八爪鱼|四件套|企业户)
  - category: 非法服务与违禁品
    weight: 3.0
    keyword: (代考|替考|保过|答案出售)
  - category: 非法服务与违禁品
    weight: 3.5
    keyword: (征信修复|洗白征信|消除黑名单)

  - category: 广告营销
    weight: 2.0
    keyword: (看房|客栈|抢定|精装|现铺|出租|转让|推出)&(产权|体验|厨房|整装|联系|房租|选房)
  - category: 广告营销
    weight: 1.5
    keyword: (楼盘|房价|首付|月供|特价房)
  - category: 广告营销
    weight: 1.5
    keyword: (优惠|打折|促销|满减|秒杀)
  - category: 广告营销
    weight: 2.0
    keyword: (课程|培训|报名|试听|学费)
  - category: 广告营销
    weight: 2.0
    keyword: (保险|投保|理赔|续保|车险)
  - category: 广告营销
    weight: 2.0
    keyword: (POS机|费率|秒到|费率低|安装)
  - category: 广告营销
    weight: 2.5
    keyword: (信用卡|套现|养卡|提额|代办)
  - category: 广告营销
    weight: 1.5
    keyword: (开业|周年庆|庆典|活动|抽奖)
  - category: 广告营销
    weight: 1.5
    keyword: (商品|热卖|爆款|推荐|热卖)
  - category: 广告营销
    weight: 2.0
    keyword: (美容|整形|微整|玻尿酸|瘦脸)

  - category: 诱导加好友/引流
    weight: 2.5
    keyword: (加微|加V|加QQ|加WX|私信)
  - category: 诱导加好友/引流
    weight: 2.5
    keyword: (回复|领取|扫码|长按|识别)
  - category: 诱导加好友/引流
    weight: 2.0
    keyword: (关注|点赞|投票|转发|分享)
  - category: 诱导加好友/引流
    weight: 2.0
    keyword: (免费送|0元领|免费送|先到先得)
  - category: 诱导加好友/引流
    weight: 2.5
    keyword: (兼职|刷单|打字|做任务|日结)
  - category: 诱导加好友/引流
    weight: 2.0
    keyword: (下载|注册|邀请|邀请码)
  - category: 诱导加好友/引流
    weight: 2.0
    keyword: (红包群|福利群|粉丝群|互动群)
  - category: 诱导加好友/引流
    weight: 2.5
    keyword: (股票|炒股|荐股|内幕|牛股)
  - category: 诱导加好友/引流
    weight: 2.5
    keyword: (老师|带单|布局|跟上|把握)

  - category: 仿冒身份
    weight: 4.0
    keyword: (冒充|仿冒|假借)&(银行|运营商|公安|法院|检察院|邮局)
  - category: 仿冒身份
    weight: 3.5
    keyword: (积分到期|积分清零|积分兑换)
  - category: 仿冒身份
    weight: 3.5
    keyword: (ETC失效|ETC过期|ETC注销|ETC停用)
  - category: 仿冒身份
    weight: 3.5
    keyword: (社保停用|医保停用|公积金封存)
  - category: 仿冒身份
    weight: 4.0
    keyword: (冒充客服|假客服|客服诈骗)
  - category: 仿冒身份
    weight: 3.5
    keyword: (快递丢失|快递理赔|包裹异常)
  - category: 仿冒身份
    weight: 3.5
    keyword: (贷款|秒批|无抵押)&(审核|放款|到账)
  - category: 仿冒身份
    weight: 3.0
    keyword: (转账|汇款|安全账户|核查)
  - category: 仿冒身份
    weight: 3.5
    keyword: (涉嫌|洗钱|诈骗|犯罪|通缉)

  - category: 利益诱导
    weight: 2.5
    keyword: (高收益|稳赚|保本|日化|年化)
  - category: 利益诱导
    weight: 2.5
    keyword: (投资|理财|项目|本金)&(回报|分红|收益)
  - category: 利益诱导
    weight: 3.0
    keyword: (虚拟货币|数字货币|比特币|以太坊|矿机)
  - category: 利益诱导
    weight: 2.5
    keyword: (原始股|上市|IPO|股权)
  - category: 利益诱导
    weight: 2.5
    keyword: (慈善|捐款|众筹|扶贫)
  - category: 利益诱导
    weight: 2.5
    keyword: (中奖|领奖|兑奖|公证费|税费)
  - category: 利益诱导
    weight: 3.0
    keyword: (互助|拆分|拆分盘|资金盘)
  - category: 利益诱导
    weight: 2.5
    keyword: (返利|消费全返|全额返现)

  - category: 情感交友诱导
    weight: 2.5
    keyword: (同城|附近|缘分|邂逅|相约)
  - category: 情感交友诱导
    weight: 2.5
    keyword: (真心|诚意|缘分|结婚|恋爱)
  - category: 情感交友诱导
    weight: 3.0
    keyword: (主播|直播|刷礼物|打赏|连麦)
  - category: 情感交友诱导
    weight: 2.5
    keyword: (游戏陪玩|CP|游戏搭子)
  - category: 情感交友诱导
    weight: 2.5
    keyword: (寂寞|孤单|深夜|陪伴|倾诉)
  - category: 情感交友诱导
    weight: 2.0
    keyword: (红娘|相亲|对象|介绍|会员)
  - category: 情感交友诱导
    weight: 2.5
    keyword: (情感|挽回|分离小三|挽回婚姻)

  - category: 威胁恐吓
    weight: 4.0
    keyword: (轰炸|呼死你|手机轰炸)
  - category: 威胁恐吓
    weight: 3.5
    keyword: (P图|合成照|伪造视频|不雅照)
  - category: 威胁恐吓
    weight: 3.5
    keyword: (举报|投诉|曝光|群发)
  - category: 威胁恐吓
    weight: 3.5
    keyword: (查封|冻结|逮捕|拘留)
  - category: 威胁恐吓
    weight: 3.0
    keyword: (跟踪|盯梢|上门|泼漆)
  - category: 威胁恐吓
    weight: 3.0
    keyword: (你死定了|弄死你|灭口|收拾你)
  - category: 威胁恐吓
    weight: 3.5
    keyword: (冒充黑社会|收数|平账|走法律程序)

  - category: 骚扰催收
    weight: 3.0
    keyword: (本金|欠款|逾期)&(结清|减免|分期)
  - category: 骚扰催收
    weight: 3.0
    keyword: (催收|法务|律师函|告知书)
  - category: 骚扰催收
    weight: 2.5
    keyword: (还款|还钱|还债|清偿)
  - category: 骚扰催收
    weight: 3.0
    keyword: (列入失信|限高|黑名单|失信人)
  - category: 骚扰催收
    weight: 2.5
    keyword: (上门|户籍地|村委会)
  - category: 骚扰催收
    weight: 2.5
    keyword: (协商|调解|谈判|减免)
  - category: 骚扰催收
    weight: 2.0
    keyword: (账单|到期|待还|未还)
  - category: 骚扰催收
    weight: 2.5
    keyword: (紧急联系人|爆通讯录|告知亲友)

  - category: 辱骂攻击
    weight: 3.5
    keyword: (你妈|你爸|你祖宗|全家死|不得好死)
  - category: 辱骂攻击
    weight: 3.5
    keyword: (傻逼|智障|废物|垃圾|人渣)
  - category: 辱骂攻击
    weight: 3.0
    keyword: (有病|神经病|脑子有病|精神有问题)
  - category: 辱骂攻击
    weight: 3.0
    keyword: (欠钱不还|老赖|老失信)
  - category: 辱骂攻击
    weight: 3.0
    keyword: (诅咒|天打雷劈|出门被车撞)

  - category: 正常信息
    weight: 0.0
    keyword: 验证码
  - category: 正常信息
    weight: 0.0
    keyword: 快递取件
  - category: 正常信息
    weight: 0.0
    keyword: 银行转账通知
  - category: 正常信息
    weight: 0.0
    keyword: 账单还款提醒
  - category: 正常信息
    weight: 0.0
    keyword: 预约确认
'''

full = os.path.join(base, 'config/seed/keywords_seed.yaml')
os.makedirs(os.path.dirname(full), exist_ok=True)
with open(full, 'w', encoding='utf-8') as f:
    f.write(keywords_seed)
print('Written: config/seed/keywords_seed.yaml')

print('\nAll 8 files written successfully.')
