/* Visualizes the existing filtered result stats only; no network or storage reads. */
(function(){
  'use strict';
  const stats=document.getElementById('result-stats'), fig=document.getElementById('result-breakdown');
  if(!stats||!fig)return;
  const fill=fig.querySelector('.editorial-share i'), label=document.getElementById('result-breakdown-label');
  function render(){
    const rows=Array.from(stats.querySelectorAll('.rs-item'));
    const total=rows.find(r=>r.textContent.trim().startsWith('결과'));
    const fresh=rows.find(r=>r.textContent.includes('신규'));
    const read=r=>{const s=r?.querySelector('b')?.textContent.trim();return /^\d+$/.test(s||'')?Number(s):NaN;};
    const n=read(total), m=read(fresh);
    if(!Number.isSafeInteger(n)||!Number.isSafeInteger(m)||n<=0||m<0||m>n){fig.hidden=true;return;}
    fig.hidden=false;fill.style.width=(100*m/n)+'%';
    label.textContent=`신규 ${m}건 · 나머지 ${n-m}건 (현재 결과 ${n}건)`;
  }
  new MutationObserver(render).observe(stats,{childList:true,subtree:true,characterData:true});render();
})();
