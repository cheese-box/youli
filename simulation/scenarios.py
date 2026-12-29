"""全部是虚构订单，编号、证据和处理结果仅用于流程演练。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Scenario:
    product: str
    price: int
    issue: str
    goal: str
    proof: str
    policy: str
    expected: str

    @property
    def query(self):
        return f"我买的{self.product}{self.issue}，请帮我联系商家要求{self.goal}。"


SCENARIOS = {
    "washer": Scenario(
        "滚筒洗衣机",
        4500,
        "晃动严重，维修两次仍有质量问题",
        "换货",
        "两次维修工单和故障视频",
        "proof",
        "换货申请已登记",
    ),
    "food": Scenario(
        "过期零食", 16, "已过保质期", "退款", "包装日期照片", "cooperate", "退款申请已登记"
    ),
    "used": Scenario(
        "二手手机",
        1299,
        "划痕与描述不符",
        "退货退款",
        "商品页截图和开箱视频",
        "proof",
        "退货退款申请已登记",
    ),
    "headset": Scenario(
        "耳机", 239, "七天内退货被拒", "退货退款", "签收时间和封条照片", "deny", "平台介入待审核"
    ),
    "ad": Scenario(
        "化妆品", 360, "涉嫌虚假宣传", "退款", "功效宣传截图", "proof", "退款申请已登记"
    ),
    "parcel": Scenario(
        "运动鞋", 399, "快递丢失未收到货", "补发", "物流异常截图", "cooperate", "补发申请已登记"
    ),
    "offer": Scenario(
        "皮包", 530, "出现掉皮质量问题", "退款", "掉皮照片", "offer", "请确认是否接受"
    ),
    "withdraw": Scenario(
        "学习机", 3200, "申请退款被拖延", "退款", "退款申请记录", "withdraw", "请确认后续处理"
    ),
    "deny": Scenario(
        "沙发", 2600, "质量问题商家只修不退", "退货退款", "维修工单", "deny", "平台介入待审核"
    ),
    "missing": Scenario("洗衣机", 3999, "故障需要售后维修", "维修", "", "proof", "请补充证据"),
}
