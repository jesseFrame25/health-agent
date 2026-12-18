// 接收 CSS 选择器，返回页面中第一个匹配的元素。脚本通过 defer 在 HTML 解析完成后执行。
const $ = selector => document.querySelector(selector);
// 用图标编号引用 index.html 中的 SVG 图形，返回可插入模板的标记字符串。
const icon = id => `<svg aria-hidden="true"><use href="#${id}"/></svg>`;
// 字段名与后端保持一致，每项依次提供显示名称和计量单位。
const fields = {water:["饮水量","ml"],steps:["步数","步"],sleep:["睡眠","小时"]};
// rows 存七天记录，metric 是趋势图当前指标，editing 保存正在编辑的日期，turns 存短期对话。
let account = null, registering = false;
let rows = [], metric = "water", editing, turns = [];

// 统一请求 /api/ 下的相对路径。method 默认 GET，data 是可选的 JSON 请求体。
// 成功时异步返回解析后的数据。模型不可用时保留后端的具体提示，其他失败抛出通用错误。
async function api(path, method="GET", data, stream=false) {
  // 附加页面当前账号标识，防止其他标签页切换账号后误写数据。
  const headers = {"Content-Type":"application/json"};
  if (stream) headers.Accept = "application/x-ndjson";
  if (account) headers["X-Account"] = String(account.id);
  const response = await fetch("/api/" + path, {
    method, headers, body:JSON.stringify(data)
  });
  if (!response.ok) {
    if (response.status === 401 && account) location.reload();
    const error = new Error((await response.json()).detail || "请求失败");
    error.status = response.status;
    throw error;
  }
  return stream ? response : response.json();
}

// 读取 rows 和 metric，重绘日期、今日卡片、指标切换按钮和七天趋势图。
// 仅更新页面，不向服务器写数据。调用前需确保已经收到七天记录。
function render() {
  // 后端按日期升序返回数据。用本地正午构造日期，避免日期字符串按 UTC 解析后发生偏移。
  const today = rows.at(-1);
  $("#date").textContent = new Date(today.day+"T12:00:00").toLocaleDateString("zh-CN",
    {year:"numeric", month:"long", day:"numeric", weekday:"long"});
  // 每次切换指标或保存后都会重新渲染，先清空旧节点防止重复添加。
  $("#cards").replaceChildren();
  $("#tabs").replaceChildren();
  for (const [key,[label,unit]] of Object.entries(fields)) {
    const card = document.createElement("button");
    card.className = "card " + key;
    const value = today[key];
    card.innerHTML = `<span class="top"><i>${icon(key)}</i>${label}</span>
      <span class="value"><b>${value?.toLocaleString() ?? "—"}</b>${unit}</span>
      <small>${value == null ? "尚未记录" : "已记录 · 点击修改"}</small>
      <svg class="decor"><use href="#${key}"/></svg>`;
    // 点击卡片时打开今天的记录，并把光标放在所选指标的输入框。
    card.onclick = () => edit(today, key);
    $("#cards").append(card);
    const tab = document.createElement("button");
    tab.textContent = label;
    tab.className = metric === key ? "on" : "";
    // 切换趋势指标时复用已有数据，无需再次请求后端。
    tab.onclick = () => {metric = key; render()};
    $("#tabs").append(tab);
  }
  // 只排除空值，保留真实的 0。下方用有效天数作为分母，没有记录时显示 0 天。
  const values = rows.map(row=>row[metric]).filter(v=>v != null);
  const avg = values.reduce((sum,v)=>sum+v,0)/values.length;
  $("#mean").textContent = values.length ?
    `日均 ${+avg.toFixed(1)} ${fields[metric][1]} · 已记录 ${values.length} 天` : "已记录 0 天";
  const chart = $("#chart");
  chart.replaceChildren();
  for (const row of rows) {
    const col = document.createElement("button");
    col.className = metric;
    col.title = row.day;
    const value = row[metric];
    // 最高柱占绘图区的 84%，上方留出数值标签的位置。零值保留短柱，未记录不画柱。
    const height = value == null ? 0 : Math.max(2, value / Math.max(1,...values)*84);
    col.innerHTML = `<strong><i style="height:${height}%"><b>${value ?? ""}</b></i></strong>
      <span>${row === today ? "今天" : row.day.slice(5).replace("-","/")}</span>`;
    // 每一列绑定自己的日期，所以空白日期也可以直接补记。
    col.onclick = () => edit(row,metric);
    chart.append(col);
  }
  if (!values.length) chart.insertAdjacentHTML("beforeend",
    '<div class="empty"><span>记录第一天，开始查看趋势</span></div>');
}

// 用 row 回填整天的数据，focus 是需要聚焦的字段名。空值显示为空白，数字 0 保留。
function edit(row, focus) {
  editing = row.day;
  $("#logDay").textContent = editing;
  for (const key in fields) $("#log").elements[key].value = row[key] ?? "";
  $("dialog").showModal();
  $("#log").elements[focus].focus();
}
// 顶部入口默认编辑今天的饮水量。
$("#edit").onclick = () => edit(rows.at(-1),"water");
// 取消只关闭弹窗，不提交表单。
$("#cancel").onclick = () => $("dialog").close();
// 拦截表单默认跳转，将三个输入框一起提交。保存成功后用服务端返回的记录刷新图表。
$("#log").onsubmit = async event => {
  event.preventDefault();
  const data = {};
  // 表单值都是字符串。先把空串变成 null，再把其余输入转成数字，避免空串被转换成 0。
  for (const [key,value] of new FormData(event.target)) data[key] = value === "" ? null : +value;
  // 三个字段都空意味着清空当天记录，提交前需要用户确认。
  if (Object.values(data).every(v=>v===null) && !confirm("确认清空这一天的记录？")) return;
  try {
    rows = await api("log/"+editing,"PUT",data);
    render();
    $("dialog").close();
  } catch { alert("保存失败，请检查数据和服务状态，或刷新日期。") }
};

// 创建一条聊天气泡。mine 表示用户发言，返回新节点，方便稍后把等待提示替换成模型回答。
function message(text, mine=false) {
  const div = document.createElement("div");
  div.className = mine ? "msg me" : "msg";
  // 将对话内容当作纯文本显示，避免把用户或模型生成的 HTML 当成网页代码执行。
  div.textContent = text;
  $("#history").append(div);
  $("#history").scrollTop = $("#history").scrollHeight;
  return div;
}

// 缓存当前页面待确认的草稿。真正允许写入的数值保存在服务端，不信任浏览器传入的数值。
let pending = null;

// 浏览器收到的网络分块可能截断一个汉字，也可能包含多行事件。解码后按完整行处理。
async function* readEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    while (true) {
      const {value, done} = await reader.read();
      if (done) break;
      buffer += value;
      const lines = buffer.split("\n");
      buffer = lines.pop();
      for (const line of lines) if (line.trim()) yield JSON.parse(line);
    }
    if (buffer.trim()) yield JSON.parse(buffer);
  } finally {
    reader.releaseLock();
  }
}

// 锁定发送和重置，避免两个请求交错显示。用户仍可在输入框中准备下一句。
function busy(active) {
  $("#ask button").disabled = $("#resetChat").disabled = active;
  // 草稿未处理时锁定版块和档案，避免丢失确认入口。
  for (const el of document.querySelectorAll("#modes button,#account,#completeProfile")) {
    el.disabled = active || !!pending;
  }
}

// 只保留成功的最近三轮，待确认的变更不作为已保存事实交给模型。
function remember(question, text) {
  turns.push({question, answer:Array.from(text).slice(0,350).join("")});
  turns = turns.slice(-3);
}

// 逐项展示原值和新值。追加量与更新后的全天总量分别标出。
function preview(reply, draft, question) {
  const card = document.createElement("div");
  card.className = "draft";
  const title = document.createElement("b");
  title.textContent = draft.day + " · 待确认";
  card.append(title);
  const lines = draft.changes.map(change => {
    const {label,unit,old,value,add} = change;
    const line = document.createElement("div");
    line.textContent = label + (add == null ? "" : "（+" + add + "）") + "  " +
      (old == null ? "未记录" : old) + " → " + value + " " + unit;
    card.append(line);
    return line.textContent;
  });
  const actions = document.createElement("div");
  actions.className = "actions";
  for (const [label,confirm] of [["确认保存",true],["取消",false]]) {
    const button = document.createElement("button");
    button.textContent = label;
    if (confirm) button.className = "primary";
    button.onclick = () => decide(confirm);
    actions.append(button);
  }
  card.append(actions);
  reply.append(card);
  pending = {draft,reply,question,summary:draft.day+" "+lines.join("，")};
  $("#question").placeholder = "回复「确认」或「取消」";
}

// 仅提交决定与令牌。等待后端提交成功后再更新看板和对话状态。
async function decide(confirm) {
  if (!pending || $("#ask button").disabled) return;
  const {draft,reply,question,summary} = pending;
  busy(true);
  try {
    rows = await api("chat/decision","POST",{token:draft.token,confirm});
    render();
    reply.textContent = confirm ? "已保存 · "+summary : "已取消，本次未修改记录。";
    if (confirm) remember(question,reply.textContent);
  } catch (error) {
    reply.textContent = error.status === 409 ? error.message : "未能确认保存结果，请刷新并核对记录。";
    if (error.status === 409) {
      try { rows = await api("week"); render(); } catch { /* 保留冲突提示，用户仍可手动刷新。 */ }
    }
  } finally {
    pending = null;
    $("#question").placeholder = "问问健康助手…";
    busy(false);
  }
}

// 仅明确的确认词触发提交。输入新问题时放弃旧草稿，避免后续误保存。
async function ask(question) {
  if (!question || $("#ask button").disabled) return;
  $("#question").value = "";
  if (pending) {
    if (/^(确认|确认保存|保存|确定|取消)[。！!]?$/u.test(question)) {
      return decide(!question.startsWith("取消"));
    }
    await decide(false);
  }
  $("#hello").hidden = true;
  busy(true);
  message(question,true);
  const reply = message("正在连接本地助手…");
  let text = "", complete = false;
  try {
    const stream = await api("chat","POST",{question,history:turns,mode},true);
    for await (const event of readEvents(stream)) {
      if (event.type === "error") throw Error(event.text);
      if (event.type === "status") reply.textContent = event.text;
      if (event.type === "delta") {
        // 首段替换等待提示，后续直接追加模型实时生成的文本。
        if (!text) reply.textContent = "";
        text += event.text;
        reply.append(document.createTextNode(event.text));
      }
      if (event.type === "done") {
        complete = true;
        if (event.draft) preview(reply,event.draft,question);
        else remember(question,text);
        const meta = document.createElement("small");
        meta.textContent = event.via;
        for (const [index,url] of event.sources.entries()) {
          const link = document.createElement("a");
          link.href = url;
          link.target = "_blank";
          link.rel = "noreferrer";
          link.textContent = " · " + (event.source_names?.[index] ?? "参考资料");
          meta.append(link);
        }
        reply.append(meta);
      }
      $("#history").scrollTop = $("#history").scrollHeight;
    }
    if (!complete) throw Error("模型连接中断，请重试。");
  } catch (error) {
    if (!complete) {
      reply.textContent = (text ? text + "\n" : "") + (/模型|Ollama/.test(error.message)
        ? error.message : "暂时无法连接助手，请稍后再试。");
      if (!$("#question").value) $("#question").value = question;
    }
  } finally {
    busy(false);
    $("#history").scrollTop = $("#history").scrollHeight;
  }
}
// 阻止浏览器刷新页面，去除输入首尾空格后发送。
$("#ask").onsubmit = event => {event.preventDefault(); ask($("#question").value.trim())};
// 重置当前页面的气泡和问答历史，恢复欢迎界面，不影响已保存的健康记录。
$("#resetChat").onclick = async () => {
  if (pending) await decide(false);
  // 只移除动态添加的消息，保留欢迎语和快捷按钮。
  document.querySelectorAll(".msg").forEach(div=>div.remove());
  turns = [];
  $("#hello").hidden = false;
  $("#question").value = "";
};
// 每个版块共用同一聊天入口。推荐问题也会提交给模型，不在前端预制回答。
const modes = {
  general:["日常版","heart","均衡膳食","把主食、蔬果和蛋白质食物搭在一起，养成规律进餐的习惯。",["早餐怎么吃更均衡？","帮我算算全天消耗多少卡路里","看看近 7 天的平均步数"]],
  diabetes:["糖友友好版","drop","主食与餐后血糖","了解常见食物的升糖指数（GI），比较主食份量与搭配。",["米饭和杂豆哪个升糖快？","控糖早餐怎么搭配？","低 GI 食物可以随便吃吗？"]],
  child:["儿童版","kid","成长中的一日三餐","少油、少盐、少添加糖，同时保证营养。代问时请告诉助手孩子的年龄。",["小学生早餐怎么搭配？","孩子的零食怎么选？","少油少盐怎么做得好吃？"]],
  muscle:["增肌版","lift","训练与蛋白质","认识富含蛋白质的食物，了解力量训练后的饮食和肌酸研究。",["哪些食物富含蛋白质？","力量训练后晚餐怎么吃？","一水肌酸适合哪些人？"]],
  fatloss:["减脂版","leaf","饱腹感与钠钾搭配","比较食物的能量密度，找出隐藏的钠，了解天然含钾食物。",["减脂期早餐怎么吃更饱？","外卖里哪些食物钠高？","高钾食物怎么搭配低钠餐？"]]
};
let mode = "general";
const conversations = new Map();

// 新开一次对话，避免前一版块的历史回答影响检索；账号的记录和档案保持不变。
function switchMode(next) {
  if (next === mode || pending || $("#ask button").disabled) return;
  // 当前对话仅在本页保存。切换时恢复各版块自己的气泡、追问历史和未发送文字。
  conversations.set(mode, {turns, nodes:[...document.querySelectorAll(".msg")], input:$("#question").value});
  const previous = conversations.get(next);
  document.querySelectorAll(".msg").forEach(node=>node.remove());
  turns = previous?.turns ?? [];
  $("#history").append(...(previous?.nodes ?? []));
  $("#hello").hidden = !!previous?.nodes.length;
  $("#question").value = previous?.input ?? "";
  $("#history").scrollTop = $("#history").scrollHeight;
  mode = next;
  sessionStorage.setItem("mode-" + account.id, mode);
  renderMode();
}

// 版块按钮的图标和名称来自本地常量，选中状态同时提供给屏幕阅读器。
for (const [key,[label,id]] of Object.entries(modes)) {
  const button = document.createElement("button");
  button.dataset.mode = key;
  button.innerHTML = icon(id) + "<span>" + label + "</span>";
  button.onclick = () => switchMode(key);
  $("#modes").append(button);
}

// 更新主题、适用人群、能耗和三个快捷问题。家长代问不展示家长能耗作为儿童目标。
function renderMode() {
  const [label,id,title,intro,questions] = modes[mode];
  const minor = account.age != null && account.age < 18;
  const proxy = mode === "child" && !minor;
  const child = minor || proxy;
  const infant = minor && account.age < 2;
  const {kcal,note,url} = account.energy;
  $("main").dataset.mode = mode;
  for (const button of $("#modes").children) {
    button.setAttribute("aria-pressed", String(button.dataset.mode === mode));
  }
  $("#formula").href = url;
  $("#estimate").textContent = proxy ? "儿童饮食咨询" :
    (account.age == null ? account.group : account.age + " 岁 · " + account.group) +
    (account.focus && !child ? " · 亚健康调理" : "") +
    (kcal ? "　日均消耗约 " + kcal.toLocaleString() + " 千卡" : "");
  $("#estimateNote").textContent = proxy ? "不套用成人档案估算儿童热量。日常记录仍属于当前账号。" : note;
  $("#completeProfile").textContent = !kcal && !child ? "完善档案" : "编辑档案";
  $("#balance").hidden = mode !== "fatloss";
  $("#topic").textContent = infant ? "先确认宝宝的月龄" : title;
  $("#intro").textContent = infant ? "2 岁以下需单独评估喂养方式，请向儿保医生咨询。" :
    child && ["muscle","fatloss"].includes(mode) ? "未成年人优先保证生长发育，不使用成人减重方案或补剂用量。" : intro;
  $("#readGuide").hidden = infant;
  $("#chatTitle").textContent = "健康助手 · " + label;
  $("#helloText").textContent = proxy ? "可以告诉我孩子几岁、平时爱吃什么。" :
    "我可以帮你回顾记录，也可以聊聊" + (infant ? "日常习惯" : title) + "。";
  $("#suggest").replaceChildren();
  const prompts = infant ? ["看看近 7 天的睡眠记录"] : child && ["fatloss","muscle"].includes(mode) ?
    ["运动后吃什么合适？","孩子早餐怎么搭配？","哪些零食适合孩子？"] : questions;
  for (const text of prompts) {
    const button = document.createElement("button");
    button.innerHTML = icon(id) + text + icon("arrow");
    button.onclick = () => ask(text);
    $("#suggest").append(button);
  }
}

// 浏览当前人群可用的摘要。链接直达来源，资料展示不依赖 Ollama 在线。
$("#readGuide").onclick = async () => {
  const section = mode;
  const list = $("#articles");
  $("#libraryTitle").textContent = modes[section][0] + " · 膳食资料";
  list.textContent = "读取中…";
  $("#library").showModal();
  try {
    const cards = await api("guides/" + section);
    if (section !== mode) return;
    list.replaceChildren();
    for (const card of cards) {
      const article = document.createElement("article");
      const title = document.createElement("h3");
      const text = document.createElement("p");
      const source = document.createElement("a");
      title.textContent = card.title;
      text.textContent = card.text;
      source.href = card.url;
      source.textContent = card.source + " ↗";
      source.target = "_blank";
      source.rel = "noreferrer";
      article.append(title,text,source);
      list.append(article);
    }
    if (!cards.length) list.textContent = "暂无适龄资料，请咨询专业人员。";
  } catch { list.textContent = "暂时无法读取本地资料，请稍后再试。"; }
};
$("#closeLibrary").onclick = () => $("#library").close();
$("#completeProfile").onclick = () => openProfile();

// 营养标签的毫克数乘以实际份量。只有钠已知时才换算食盐当量，空值不记作零。
function updatePortion() {
  const form = $("#portion"), output = $("#portionResult");
  const {sodium,potassium,grams} = form.elements;
  if (!form.checkValidity()) {
    output.value = "请检查数值和实际食用量";
    return;
  }
  if (!sodium.value && !potassium.value) {
    output.value = "请填写钠或钾的含量";
    return;
  }
  const factor = grams.valueAsNumber / 100;
  const na = sodium.valueAsNumber * factor, k = potassium.valueAsNumber * factor;
  output.value = (sodium.value ? "钠 " + +na.toFixed(1) + " 毫克（约合食盐 " + +(na/400).toFixed(2) + " 克）" : "钠未知") +
    " · " + (potassium.value ? "钾 " + +k.toFixed(1) + " 毫克" : "钾未知");
}
$("#portion").oninput = updatePortion;
$("#portion").onsubmit = event => event.preventDefault();
$("#balance").onclick = () => { updatePortion(); $("#minerals").showModal(); };
$("#closeMinerals").onclick = () => $("#minerals").close();
// 在登录和注册之间切换，保留邮箱但清除密码，避免误用浏览器原先填入的值。
function setAuthMode(create) {
  registering = create;
  const fields = $("#credentials").elements;
  $("#authTitle").textContent = create ? "创建账号" : "欢迎回来";
  $("#authIntro").textContent = create ? "使用邮箱注册本机账号，无需验证码" : "登录后查看你的健康手记";
  $("#repeat").hidden = !create;
  fields.confirm.required = create;
  fields.confirm.disabled = !create;
  fields.password.autocomplete = create ? "new-password" : "current-password";
  fields.password.value = fields.confirm.value = "";
  $("#authError").textContent = "";
  $("#submitAuth").textContent = create ? "注册并设置档案" : "登录";
  $("#toggleAuth").textContent = create ? "已有账号？去登录" : "没有账号？注册新账号";
}
$("#toggleAuth").onclick = () => setAuthMode(!registering);

// 昵称仅用于界面显示。没设置时使用通用问候，不在看板上展示完整邮箱。
function showIdentity() {
  const name = account.nickname;
  $("#greeting").textContent = name ? "你好，" + name + "！" : "你好！";
  $(".avatar").textContent = Array.from(name || account.email)[0].toUpperCase();
}

// 加载档案与当前账号的七天记录。注册成功后直接打开可跳过的档案表单。
async function enterDashboard(created=false) {
  account = await api("profile");
  rows = await api("week");
  showIdentity();
  const saved = sessionStorage.getItem("mode-" + account.id);
  mode = Object.hasOwn(modes,saved) ? saved : "general";
  renderMode();
  render();
  $("#gate").hidden = true;
  $("main").hidden = $("#account").hidden = $("#logout").hidden = false;
  $("#status").textContent = "本地运行中";
  $("#status").className = "ok";
  if (created) openProfile(true);
}

// 提交时只发送邮箱和密码，确认密码仅用于浏览器中的一致性检查。
$("#credentials").onsubmit = async event => {
  event.preventDefault();
  const fields = event.target.elements;
  if (registering && fields.confirm.value !== fields.password.value) {
    $("#authError").textContent = "两次输入的密码不一致";
    return;
  }
  $("#submitAuth").disabled = $("#toggleAuth").disabled = true;
  $("#authError").textContent = "";
  try {
    await api(registering ? "register" : "login", "POST", {
      email: fields.email.value.trim(), password: fields.password.value
    });
    event.target.reset();
    await enterDashboard(registering);
    channel?.postMessage("changed");
  } catch (error) {
    $("#authError").textContent = error.status ? error.message : "连接失败，请检查服务后重试";
  } finally {
    $("#submitAuth").disabled = $("#toggleAuth").disabled = false;
  }
};

// 每次打开都从已保存的档案重新回填，取消编辑不会修改页面状态。
function openProfile(first=false) {
  $("#profileEmail").textContent = account.email;
  $("#profileError").textContent = "";
  $("#closeProfile").textContent = first ? "稍后再说" : "取消";
  for (const key of ["nickname","height","weight","stride","age","sex","activity","focus"]) {
    $("#profile").elements[key].value = account[key] ?? "";
  }
  $("#profile").elements.special.checked = account.special;
  $("#profileDialog").showModal();
}
$("#account").onclick = () => openProfile();
$("#closeProfile").onclick = () => $("#profileDialog").close();

// 保留昵称文本，数字字段留空时提交 null，允许用户清除先前填写的值。
$("#profile").onsubmit = async event => {
  event.preventDefault();
  const data = Object.fromEntries(new FormData(event.target));
  for (const key of ["height","weight","stride","age"]) data[key] = data[key] === "" ? null : Number(data[key]);
  for (const key of ["sex","activity","focus"]) data[key] ||= null;
  data.special = event.target.elements.special.checked;
  try {
    account = await api("profile", "PUT", data);
    showIdentity();
    conversations.clear();
    $("#resetChat").click();
    renderMode();
    $("#profileDialog").close();
  } catch (error) {
    $("#profileError").textContent = error.status ? error.message : "保存失败，请重试";
  }
};

// 同一浏览器共享 Cookie，账号变化时刷新其他标签页，避免继续显示上个账号的记录。
const channel = "BroadcastChannel" in window ? new BroadcastChannel("health-auth") : null;
if (channel) channel.onmessage = () => location.reload();
$("#logout").onclick = async () => {
  try {
    await api("logout", "POST", {});
    channel?.postMessage("changed");
    location.reload();
  } catch { alert("退出失败，请刷新后重试"); }
};

// 首次打开时尝试恢复会话。未登录与服务断开分别提示。
$("#welcome").append($(".mascot").cloneNode(true));
setAuthMode(false);
enterDashboard().catch(error => {
  $("#gate").hidden = false;
  $("#status").textContent = error.status === 401 ? "未登录" : "连接失败，请刷新";
});
