import { draw } from "./art.js";
draw();
const $ = id => document.getElementById(id);
let register = false;
$("changeMode").onclick = () => {
  register = !register;
  $("headline").textContent = register ? "创建个人空间" : "登录个人空间";
  $("loginButton").textContent = register ? "注册并登录" : "登录";
  $("changeMode").textContent = register ? "已有账号，返回登录" : "使用邀请码注册";
  $("inviteField").hidden = !register;
  $("invite").required = register;
  $("username").placeholder = register ? "3–32 位字母、数字或下划线" : "输入用户名";
  $("password").value = "";
  $("password").minLength = register ? 10 : 1;
  $("password").placeholder = register ? "至少 10 位" : "输入密码";
  $("password").autocomplete = register ? "new-password" : "current-password";
  $("issue").textContent = "";
};
$("accountForm").onsubmit = async e => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  if (!register) delete body.invite;
  $("loginButton").disabled = $("changeMode").disabled = true;
  try {
    const res = await fetch(register ? "/auth/register" : "/auth/login", {
      method: "POST", headers: {"Content-Type":"application/json","X-Agent-Client":"web"},
      body: JSON.stringify(body),
    });
    if (!res.ok) throw Error((await res.json()).detail);
    localStorage.setItem("accountChange", crypto.randomUUID());
    location.replace("/");
  } catch (err) {
    $("issue").textContent = err.message || "暂时无法连接，请重试。";
    $("loginButton").disabled = $("changeMode").disabled = false;
  }
};
