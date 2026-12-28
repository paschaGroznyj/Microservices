/* Load after blob-bots.js. Opt-in sidebar only; no profile/TG status guessing. */
(function(){
 'use strict';
 function start(){
  const root=document.querySelector('.sidebar');
  if(root&&window.BlobBots&&!window.__blobBotsSidebar)window.__blobBotsSidebar=BlobBots.attach(root);
 }
 if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();
})();
