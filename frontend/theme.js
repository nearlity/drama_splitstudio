// 主题切换：html.dark/light + localStorage（key 与主系统 LocalMiniDrama 一致）
(function(){
  var KEY='lmd-theme-v2';
  var saved=null;
  try{saved=localStorage.getItem(KEY)}catch(e){}
  if(saved!=='dark'&&saved!=='light')saved='light'; // 默认亮色，与主系统一致
  var root=document.documentElement;
  root.classList.remove('dark','light');
  root.classList.add(saved);
})();
function ssToggleTheme(){
  var root=document.documentElement;
  var next=root.classList.contains('dark')?'light':'dark';
  root.classList.remove('dark','light');
  root.classList.add(next);
  try{localStorage.setItem('lmd-theme-v2',next)}catch(e){}
  var b=document.getElementById('themeBtn');
  if(b)b.textContent=next==='dark'?'🌙':'☀️';
}
function ssThemeBtnLabel(){
  var b=document.getElementById('themeBtn');
  if(b)b.textContent=document.documentElement.classList.contains('dark')?'🌙':'☀️';
}
