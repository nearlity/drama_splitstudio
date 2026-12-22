// SplitStudio 公共鉴权助手
const SS={token:localStorage.getItem('ss_token')||'',user:null};
function ssSetToken(tok){
  SS.token=tok;localStorage.setItem('ss_token',tok);
  document.cookie='ss_token='+tok+';path=/;max-age=43200;SameSite=Lax';
}
function ssClearToken(){
  SS.token='';localStorage.removeItem('ss_token');
  document.cookie='ss_token=;path=/;max-age=0';
}
function ssLogout(){ssClearToken();location.href='/login.html'}
async function ssFetch(url,opts){
  opts=opts||{};opts.headers=Object.assign({},opts.headers||{});
  if(SS.token)opts.headers.Authorization='Bearer '+SS.token;
  return fetch(url,opts);
}
async function ssJson(url,opts){
  const r=await ssFetch(url,opts);
  let j={};try{j=await r.json()}catch(e){}
  if(!r.ok)throw new Error(j.error||('HTTP '+r.status));
  return j;
}
// 页面引导：支持主系统带 ?token= 跳转过来；校验会话，非管理员拦截
async function ssBoot(){
  const q=new URLSearchParams(location.search);
  const tk=q.get('token');
  if(tk){ssSetToken(tk);q.delete('token');const rest=q.toString();history.replaceState(null,'',location.pathname+(rest?('?'+rest):''));}
  try{
    const r=await ssFetch('/api/auth/me');
    if(!r.ok){ssClearToken();location.href='/login.html?next='+encodeURIComponent(location.pathname+location.search);return null}
    const j=await r.json();SS.user=j.user;
    if(SS.user.role!=='admin'){
      document.body.innerHTML='<div style="padding:60px;text-align:center;color:#ff6b5b;font-size:16px">仅管理员可使用本系统（当前角色：'+SS.user.role+'）</div>';
      return null;
    }
    return SS.user;
  }catch(e){
    ssClearToken();location.href='/login.html?next='+encodeURIComponent(location.pathname+location.search);return null;
  }
}
