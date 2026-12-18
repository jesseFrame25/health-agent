# 使用 FastAPI 测试客户端在进程内发送请求，无需启动独立的 Web 服务器。
import os
import json
import sqlite3
from contextlib import closing

import tempfile
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

# 不触碰正式数据库，模拟 Ollama 返回内容，另用真实模型做端到端验证。
temp = tempfile.TemporaryDirectory()
# main 在导入时就会建表，必须先设置环境变量，再导入应用模块。
os.environ.update(DB_PATH=temp.name + "/test.db", OLLAMA_URL="http://ollama.test")
from main import app, days
from accounts import DB, import_legacy
from agent import generate, search_guides, summary, walking_context
from main import Turn
from planner import ToolCall

client = TestClient(app)


# 把问题和可选历史包装成真实的请求格式，返回原始响应，方便断言状态码和正文。
def ask(question, history=None):
    return client.post("/api/chat", json={"question": question, "history": history or []})


# 根据正文和停止原因构造模拟的 Ollama 响应。附带请求对象，供 raise_for_status 检查。
def completion(content, reason="stop"):
    lines = [{"message":{"thinking":"内部内容","content":""}, "done":False},
             {"message":{"content":content}, "done":False},
             {"message":{"content":""}, "done":True, "done_reason":reason}]
    from contextlib import nullcontext
    return nullcontext(httpx.Response(200, request=httpx.Request("POST", "http://ollama.test"),
                                      text="\n".join(json.dumps(line) for line in lines)))


# 覆盖聊天接口、检索、工具计算、数据存取以及模型异常处理。
class TestHealth(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        """原有业务测试共用一个独立的已登录账号。"""
        result = client.post("/api/register", json=dict(email="tests@example.com", password="tests-only-123"))
        assert result.status_code == 201, result.text

    # 每个测试前新建七天的内存样例，只有今天有值。这些样例不写入数据库。
    def setUp(self):
        self.rows = [dict(day=d, water=None, steps=None, sleep=None) for d in days()]
        self.rows[-1].update(water=1000, steps=10000, sleep=7.5)

    @patch("agent.httpx.post")
    # post 由 @patch 注入，代替真实的网络调用。逐个检查各类问题都提交给模型并使用模型回复。
    @patch("agent.httpx.stream")
    def test_every_question_uses_model(self, stream, post):
        post.return_value = httpx.Response(200, request=httpx.Request("POST","http://ollama.test"),
                                           json={"response": '{"tool":"answer"}'})
        stream.side_effect = lambda *a, **kw: completion("模型最终回复")
        for i, q in enumerate(("今天的记录", "那昨天呢", "失眠能吃什么药", "帮我算算今天消耗多少卡路里",
                               "怎么早睡", "Python是什么"), 1):
            result = ask(q).json()
            self.assertEqual(result["text"], "模型最终回复")
            self.assertEqual(post.call_count, i)
            # 读取最近一次调用的 JSON 请求体，确认默认开启思考且最新消息含有原问题。
            self.assertIn(q,post.call_args.kwargs["json"]["prompt"])
            payload = stream.call_args.kwargs["json"]
            self.assertTrue(payload["stream"])
            self.assertTrue(payload["think"])
            self.assertIn(q, payload["messages"][-1]["content"])

    @patch("main.generate", return_value="模型回复")
    # model 代替 generate。检查命中时资料进入系统消息，未命中时不附无关链接。
    @patch("main.choose_tool", return_value=ToolCall(tool="search_guides"))
    def test_retrieval(self, choose, model):
        result = ask("喝咖啡怎么影响睡眠").json()
        self.assertTrue(result["sources"])
        self.assertIn("咖啡因", model.call_args.args[0][0]["content"])
        self.assertEqual(search_guides.invoke({"question":"Python是什么"}), [])
        result = ask("Python是什么").json()
        self.assertFalse(result["sources"])
        self.assertIn("未匹配", model.call_args.args[0][0]["content"])

    @patch("main.generate", return_value="步行消耗约210千卡")
    # 模拟第二轮补充体重与步长。检查不同单位得到同一结果，并验证历史消息的先后顺序。
    @patch("main.choose_tool", return_value=ToolCall(tool="walking_energy"))
    def test_followup(self, choose, model):
        client.put("/api/log/"+days()[-1], json=dict(water=1000, steps=10000, sleep=7.5))
        turn = dict(question="帮我算算今天消耗多少卡路里", answer="请问体重和步长？")
        for detail in ("60 公斤，每步 70 厘米", "120斤，走了7公里", "60kg 步长0.7米"):
            self.assertEqual(ask(detail, [turn]).status_code, 200)
            # 检查发给模型的实际参数，避免只验证模拟函数预先指定的固定回复。
            messages = model.call_args.args[0]
            self.assertIn("210千卡", messages[-1]["content"])
            self.assertEqual(messages[1]["content"], turn["question"])
            self.assertEqual(messages[2]["content"], turn["answer"])
        self.assertIn("追问", walking_context("60公斤，步长70米", [Turn(**turn)], self.rows))

    # 同一天写两次应覆盖旧值。昨天的零值要计入平均，其余未记录的日期应排除。
    def test_stats(self):
        yesterday, today = days()[-2:]
        for day, value in [(today, 200), (yesterday, 0), (today, 300)]:
            response = client.put("/api/log/"+day, json=dict(water=value, sleep=None, steps=0))
            self.assertEqual(response.status_code, 200)
        rows = client.get("/api/week").json()
        self.assertEqual(len(rows), 7)
        self.assertEqual(rows[-1]["water"], 300)
        self.assertIn("150 ml（2 天）", summary.invoke(dict(rows=rows, topic="water")))

    # 区分请求格式校验失败（422）和业务日期越界（400），并检查问题及历史轮数限制。
    def test_limits(self):
        for day, value, code in [(days()[-1], 25, 422), ("2000-01-01", 8, 400)]:
            response = client.put("/api/log/"+day, json=dict(water=None, steps=0, sleep=value))
            self.assertEqual(response.status_code, code)
        self.assertEqual(ask("  ").status_code, 422)
        self.assertEqual(ask("test", [dict(question="x", answer="y")]*4).status_code, 422)

    @patch("agent.httpx.post", side_effect=httpx.ConnectError("offline"))
    # 让模拟请求抛出连接异常，验证接口会明确提示模型不可用。
    def test_offline(self, post):
        response = ask("今天的记录")
        self.assertEqual(response.status_code, 503)
        self.assertIn("Ollama", response.json()["detail"])

    @patch("agent.httpx.stream")
    # 首次模拟生成达到上限，第二次模拟正常结束。确认最终只返回完整回答。
    def test_truncation(self, post):
        post.side_effect = [completion("", "length"), completion("完整回答")]
        self.assertEqual("".join(generate([])), "完整回答")


class AccountTests(unittest.TestCase):
    """每个账号使用独立的 Cookie，测试只访问临时数据库。"""

    def register(self, email):
        """返回已注册并处于登录状态的浏览器客户端。"""
        browser = TestClient(app)
        response = browser.post("/api/register", json={"email":email, "password":"sample-pass-01"})
        self.assertEqual(response.status_code, 201, response.text)
        return browser

    def test_auth(self):
        """覆盖无会话、重复注册、登出、错误密码、重新登录和跨站写入。"""
        guest = TestClient(app)
        for path in ("profile", "week"):
            self.assertEqual(guest.get("/api/"+path).status_code, 401)
        self.assertEqual(guest.post("/api/chat", json={"question":"今天"}).status_code, 401)
        self.assertEqual(guest.put("/api/log/"+days()[-1], json=dict(water=10,sleep=None,steps=None)).status_code,401)
        invalid = guest.post("/api/register", json={"email":"bad","password":"private-value"})
        self.assertEqual(invalid.status_code, 422)
        self.assertNotIn("private-value", invalid.text)
        browser = self.register("Case@example.com")
        credentials = dict(email="case@example.com",password="sample-pass-01")
        self.assertEqual(guest.post("/api/register",json=credentials).status_code,409)
        guest.cookies.update(browser.cookies)
        self.assertEqual(browser.post("/api/logout").status_code,200)
        self.assertEqual(guest.get("/api/profile").status_code,401)
        self.assertEqual(browser.post("/api/login",json=dict(credentials,password="incorrect")).status_code,401)
        self.assertEqual(browser.post("/api/login",json=credentials).status_code,200)
        self.assertEqual(browser.put("/api/profile",headers={"origin":"https://other.example"},json={}).status_code,403)

    @patch("main.generate", return_value="模型回复")
    @patch("main.choose_tool", return_value=ToolCall(tool="walking_energy"))
    def test_isolation(self, choose, model):
        """两个用户同日写入互相独立，模型只收到当前账号的数值。"""
        a, b = self.register("one@example.com"), self.register("two@example.com")
        profile = dict(nickname="不进模型",height=175,weight=60,stride=70)
        self.assertEqual(a.put("/api/profile",json=profile).status_code,200)
        self.assertEqual(a.put("/api/profile",json={"weight":-1}).status_code,422)
        self.assertIsNone(b.get("/api/profile").json()["weight"])
        self.assertEqual(a.get("/api/profile").json()["height"],175)
        self.assertEqual(b.get("/api/week",headers={"X-Account":str(a.get("/api/profile").json()["id"])}).status_code,401)
        for browser, count in [(a,10000),(b,123)]:
            browser.put("/api/log/"+days()[-1],json=dict(water=None,steps=count,sleep=None))
        for browser, count in [(a,10000),(b,123)]:
            self.assertEqual(browser.get("/api/week").json()[-1]["steps"],count)
            browser.post("/api/chat",json={"question":"今天步行消耗多少卡路里"})
            messages = str(model.call_args.args[0])
            self.assertEqual("210千卡" in messages, browser is a)
            self.assertEqual("身高(cm)=175" in messages, browser is a)
            self.assertNotIn("不进模型", messages)
            self.assertNotIn("@example.com", messages)

    def test_legacy(self):
        """旧版记录默认不可见，仅本机导入命令可分配一次。"""
        with closing(sqlite3.connect(DB)) as db, db:
            db.execute("CREATE TABLE habits(day TEXT PRIMARY KEY,water INTEGER,steps INTEGER,sleep REAL)")
            db.execute("INSERT INTO habits VALUES(?,651,NULL,NULL)",(days()[-1],))
        a = self.register("old@example.com")
        self.assertIsNone(a.get("/api/week").json()[-1]["water"])
        self.assertEqual(import_legacy("old@example.com"),1)
        self.assertEqual(a.get("/api/week").json()[-1]["water"],651)
        with self.assertRaises(ValueError):
            import_legacy("one@example.com")


class ChatActionTests(unittest.TestCase):
    """覆盖模型选择工具后的实际接口，包括草稿权限与流式协议。"""

    @classmethod
    def setUpClass(cls):
        """使用两个隔离的测试账号。"""
        cls.owner = AccountTests().register("writer@example.com")
        cls.other = AccountTests().register("viewer@example.com")

    def setUp(self):
        """每个测试都从同一条已填写的记录开始。"""
        self.path = "/api/log/" + days()[-1]
        self.owner.put(self.path,json=dict(water=1500, steps=8000, sleep=7.5))

    def proposal(self):
        """模拟模型提出追加饮水，实际经过后端的草稿生成流程。"""
        with patch("main.choose_tool",return_value=ToolCall(tool="record_health",add_water=300)):
            result = self.owner.post("/api/chat",json={"question":"又喝了300毫升水"}).json()
        draft = result["draft"]
        self.assertEqual(len(draft["changes"]),1)
        self.assertEqual(draft["changes"][0]["value"],1800)
        return {"token":draft["token"], "confirm":True}

    @patch("main.choose_tool",return_value=ToolCall(tool="record_health",water=300))
    def test_unsubstantiated_draft(self, choose):
        """即使模型误选记录工具，也不把杯数、计划或多日数据直接当成毫升数。"""
        for q in ("今天喝了一杯水","明天打算喝300毫升水","昨天和今天各喝300毫升"):
            self.assertIsNone(self.owner.post("/api/chat",json={"question":q}).json()["draft"])

    def test_confirm(self):
        """未经确认不写入，其他账号无法确认，同一令牌不能重复增加饮水。"""
        data = self.proposal()
        path = "/api/chat/decision"
        self.assertEqual(self.owner.get("/api/week").json()[-1]["water"],1500)
        self.assertEqual(self.other.post(path,json=data).status_code,409)
        self.assertEqual(self.owner.post(path,json={**data,"water":999}).status_code,422)
        row = self.owner.post(path,json=data).json()[-1]
        self.assertEqual((row["water"],row["sleep"],row["steps"]),(1800,7.5,8000))
        self.assertEqual(self.owner.post(path,json=data).status_code,409)

    def test_cancel_conflict(self):
        """取消后草稿失效，其他页面修改后的记录不能被旧草稿覆盖。"""
        path = "/api/chat/decision"
        data = self.proposal()
        self.assertEqual(self.owner.post(path,json={**data,"confirm":False}).json()[-1]["water"],1500)
        self.assertEqual(self.owner.post(path,json=data).status_code,409)
        data = self.proposal()
        self.owner.put(self.path,json=dict(water=1200,steps=8000,sleep=None))
        self.assertEqual(self.owner.post(path,json=data).status_code,409)

    @patch("main.choose_tool",return_value=ToolCall(tool="summary"))
    @patch("agent.httpx.stream")
    def test_stream(self, stream, choose):
        """正文按片段送达，独立的模型思考字段不外传。"""
        stream.return_value = completion("饮水1500毫升")
        headers = {"Accept":"application/x-ndjson"}
        response = self.owner.post("/api/chat",headers=headers,json={"question":"今天喝了多少水"})
        events = [json.loads(line) for line in response.iter_lines()]
        self.assertEqual(events[0]["type"],"status")
        self.assertEqual(events[-1]["type"],"done")
        self.assertEqual([e["text"] for e in events if e["type"]=="delta"],["饮水1500毫升"])
        self.assertNotIn("内部内容",response.text)


class NutritionTests(unittest.TestCase):
    """检查知识库、分人群检索、档案迁移和实际提交给模型的提示词。"""

    @classmethod
    def setUpClass(cls):
        """只操作临时库中的独立账号。"""
        cls.web = TestClient(app)
        result = cls.web.post("/api/register", json=dict(email="diet@example.com", password="test-diet-2026"))
        assert result.status_code == 201
        cls.adult = dict(age=25, sex="male", activity="low", height=175, weight=65, stride=70)

    def test_age_groups(self):
        """关键年龄边界与未知年龄要分开。"""
        from energy import age_group
        for age, label in [(None,"年龄未填"), (0,"婴幼儿"), (2,"学龄前儿童"), (6,"学龄儿童与青少年"),
                           (17,"学龄儿童与青少年"), (18,"成年人"), (64,"成年人"), (65,"老年人"), (80,"高龄老年人")]:
            self.assertEqual(age_group(age), label)

    def test_migration(self):
        """在旧版用户表上连续启动两次，不丢失账号或记录。"""
        from accounts import initialize
        with tempfile.TemporaryDirectory() as folder, patch("accounts.DB", folder+"/old.db"):
            with closing(sqlite3.connect(folder+"/old.db")) as db:
                db.executescript("""
                CREATE TABLE users(id INTEGER PRIMARY KEY,email TEXT,password_hash TEXT,nickname TEXT,
                                   height REAL,weight REAL,stride REAL);
                INSERT INTO users VALUES(1,'old@example.com','hash','旧账号',175,68,70);
                CREATE TABLE daily_logs(user_id INTEGER,day TEXT,water INTEGER,steps INTEGER,sleep REAL);
                INSERT INTO daily_logs VALUES(1,'2026-01-01',800,3600,7);
                """)
                initialize()
                initialize()
                self.assertEqual(db.execute("SELECT nickname,weight,age,special FROM users").fetchone(),("旧账号",68,None,0))
                self.assertEqual(db.execute("SELECT steps FROM daily_logs").fetchone(),(3600,))

    def test_profile(self):
        """保存后可再次读取，旧客户端不会清空新增字段，非法选项和年龄均被拦截。"""
        path = "/api/profile"
        data = {**self.adult, "focus":"wellness"}
        self.assertEqual(self.web.put(path,json=data).status_code,200)
        self.web.put(path,json=dict(height=175,weight=65))
        result = self.web.get(path).json()
        self.assertEqual((result["age"],result["focus"],result["energy"]["kcal"]),(25,"wellness",2734))
        for bad in [dict(age=-1),dict(age=121),dict(age=12.5),dict(age=True),dict(activity="guess"),dict(focus="diagnosis")]:
            self.assertEqual(self.web.put(path,json=bad).status_code,422)
        self.assertEqual(self.web.post("/api/chat",json=dict(question="早餐",mode="bad")).status_code,422)
        self.assertEqual(TestClient(app).get("/api/guides/general").status_code,401)

    def test_daily_energy(self):
        """用独立样例验证年龄、性别和活动档位的影响，不用步数补齐参数。"""
        from energy import daily_energy
        estimate = lambda **changes: daily_energy({**self.adult,**changes})[0]
        self.assertEqual(estimate(),2734)
        self.assertEqual(estimate(age=35),2626)
        self.assertEqual(estimate(sex="female"),2345)
        self.assertEqual(estimate(activity="inactive"),2536)
        for args in [dict(age=18),dict(age=None),dict(activity=None),dict(sex=None),dict(special=True)]:
            self.assertIsNone(estimate(**args))

    @patch("main.generate",return_value=["流式模型回答"])
    @patch("main.choose_tool",return_value=ToolCall(tool="answer"))
    def test_same_question(self, choose, model):
        """同一问题在五个模式中都经模型回答，但命中五份不同的资料。"""
        self.web.put("/api/profile",json={**self.adult,"focus":None})
        targets = {"general":"一餐怎么搭","child":"孩子的清淡三餐","diabetes":"主食份量与搭配",
                   "muscle":"蛋白质从哪来","fatloss":"减脂时怎么安排三餐"}
        for mode, title in targets.items():
            result = self.web.post("/api/chat",json=dict(mode=mode,question="早餐怎么吃？")).json()
            self.assertEqual(result["text"],"流式模型回答")
            self.assertEqual(len(result["sources"]),len(result["source_names"]))
            prompt = model.call_args.args[0][0]["content"]
            self.assertIn(title,prompt)
            if mode == "child":
                self.assertNotIn("身高(cm)",prompt)
                self.assertNotIn("25周岁",prompt)
        self.assertEqual(model.call_count,5)
        self.assertEqual(choose.call_count,5)

    def test_sensitive_retrieval(self):
        """成年人、肾病患者、代问者和未成年人的检索边界。"""
        from diet import audience, library
        for profile, question, allowed in [
            (self.adult,"肌酸怎么用",True), ({}, "肌酸用量",False),
            (self.adult,"肾功能不全可以吃肌酸吗",False), (self.adult,"给12岁孩子用肌酸",False),
            ({"age":15},"肌酸用量",False), ({"age":75},"肌酸用量",False),
            ({"age":25,"special":True},"肌酸用量",False)]:
            group = audience("muscle",profile,question)
            cards = search_guides.invoke(dict(mode="muscle",group=group,question=question))
            self.assertEqual("3～5 克" in str(cards),allowed)
        self.assertNotIn("3～5 克",str(library("muscle",{"age":12})))
        self.assertNotIn("成人减脂",str(library("fatloss",{"age":15})))
        self.assertIn("学龄前",str(library("child",{"age":4})))
        self.assertEqual(library("child",{"age":1}),[])

    def test_nutrition_topics(self):
        """普通模式也能查具体 GI 和钠钾问题，生活偏好及高龄档案额外命中适用内容。"""
        from diet import audience
        for question, expected, profile in [
            ("白米饭和绿豆哪个升糖快","高 GI",{}), ("食物GI怎么划分","GI≤55",{}),
            ("哪些食物高钠高钾","香蕉",{}), ("哪些食物高钠高钾","咸菜",{}),
            ("钠钾怎么配比","保钾利尿剂",{}), ("早餐怎么吃","软饭",{"age":81}),
            ("早餐怎么吃","生活调理",{"focus":"wellness"})]:
            cards = search_guides.invoke(dict(question=question,group=audience("general",profile,question)))
            self.assertIn(expected,str(cards))

    @patch("main.generate",return_value=["模型结果"])
    @patch("main.choose_tool",return_value=ToolCall(tool="walking_energy"))
    def test_totals(self, choose, model):
        """即使模型把全天误判为步行也应提供日均估算，儿童版禁止沿用成人结果。"""
        self.web.put("/api/profile",json=self.adult)
        for mode in ("general","child"):
            result = self.web.post("/api/chat",json=dict(mode=mode,question="帮我算算今天消耗多少卡路里")).json()
            self.assertEqual("2734" in model.call_args.args[0][-1]["content"],mode=="general")
            self.assertEqual("加拿大卫生部" in str(result["source_names"]),mode=="general")

    def test_age_mentions(self):
        """中文年龄应按完整数字识别，代问时不能截取成年年龄的末位。"""
        from diet import audience
        self.assertTrue(audience("muscle", self.adult, "二十五岁适合肌酸吗")["athlete"])
        self.assertFalse(audience("muscle", self.adult, "十二岁可以吃肌酸吗")["athlete"])
        self.assertEqual(audience("child", self.adult, "三岁早餐")["stage"], "preschool")
        self.assertEqual(audience("child", self.adult, "小学生早餐")["stage"], "school")
