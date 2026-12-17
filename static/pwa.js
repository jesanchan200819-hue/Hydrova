'use strict';
// Loaded after app.js: uses Hydrova's authenticated API and current session.
let installPrompt=null,pushReg=null,pushBusy=false;
const pushSupported=()=>window.isSecureContext&&'serviceWorker' in navigator&&'PushManager' in window&&'Notification' in window;
const standalone=()=>window.matchMedia('(display-mode: standalone)').matches||navigator.standalone===true;
const pwaMsg=(text)=>{$('pushStatus').textContent=text;};
const localAccount=()=>{try{return localStorage.getItem('hydrovaPushAccount');}catch{return null;}};
function setLocalAccount(email){try{if(email)localStorage.setItem('hydrovaPushAccount',email);else localStorage.removeItem('hydrovaPushAccount');}catch{}}
// Installation is mobile-only. Do not infer mobile from viewport size alone.
const ua=navigator.userAgent||'';
const appleMobile=/iPhone|iPad|iPod/i.test(ua)||(navigator.platform==='MacIntel'&&navigator.maxTouchPoints>1);
const androidMobile=/Android/i.test(ua);
const mobileInstall=window.isSecureContext&&(appleMobile||androidMobile);
let installedThisPage=false,installBusy=false;
const installButtons=['installHome','installApp'].map(id=>$(id));
const installDialog=$('installGuide');
function syncInstallButtons(){
 const visible=mobileInstall&&!standalone()&&!installedThisPage&&!installBusy&&(appleMobile||Boolean(installPrompt));
 for(const button of installButtons)button.hidden=!visible;
 if((standalone()||installedThisPage)&&installDialog.open)installDialog.close();
}
window.addEventListener('beforeinstallprompt',e=>{
 // Suppress browser promotion; Android installation is initiated by our button.
 e.preventDefault();if(androidMobile&&!standalone()&&!installedThisPage){installPrompt=e;syncInstallButtons();}
});
window.addEventListener('appinstalled',()=>{installedThisPage=true;installPrompt=null;syncInstallButtons();});
const displayMode=window.matchMedia('(display-mode: standalone)');
if(displayMode.addEventListener)displayMode.addEventListener('change',syncInstallButtons);
else if(displayMode.addListener)displayMode.addListener(syncInstallButtons);
window.addEventListener('pageshow',syncInstallButtons);
document.addEventListener('visibilitychange',syncInstallButtons);
async function installHydrova(){
 if(!mobileInstall||standalone()||installedThisPage||installBusy)return;
 if(appleMobile){if(!installDialog.open)installDialog.showModal();return;}
 if(!installPrompt)return;
 const prompt=installPrompt;installPrompt=null;installBusy=true;syncInstallButtons();
 try{await prompt.prompt();const choice=await prompt.userChoice;if(choice?.outcome==='accepted')installedThisPage=true;}
 catch(e){console.warn('Hydrova installation prompt unavailable:',e);}
 finally{installBusy=false;syncInstallButtons();}
}
for(const button of installButtons)button.onclick=installHydrova;
$('closeInstallGuide').onclick=()=>installDialog.close();
syncInstallButtons();
if('serviceWorker' in navigator&&window.isSecureContext){pushReg=navigator.serviceWorker.register('/sw.js').then(()=>navigator.serviceWorker.ready).catch(()=>null);}
async function registration(){return pushReg?await pushReg:null;}
function keyBytes(key){const raw=atob(key.replace(/-/g,'+').replace(/_/g,'/').padEnd(Math.ceil(key.length/4)*4,'='));return Uint8Array.from(raw,c=>c.charCodeAt(0));}
// Device permission and explicit account opt-in survive app closure. Never request permission on startup.
let pushSync=null;
async function reconcilePush(){
 if(!session)return;const token=session.token,email=session.email;const same=()=>session?.token===token;
 $('enablePush').disabled=true;$('disablePush').disabled=true;$('testPush').disabled=true;
 if(!pushSupported()){pwaMsg('Push needs HTTPS and a supported browser. On iPhone, install Hydrova to your Home Screen first (iOS 16.4+).');return;}
 try{
  const reg=await registration();if(!reg)throw new Error('Could not start the notification service worker.');if(!same())return;
  let sub=await reg.pushManager.getSubscription();if(!same())return;
  if(localAccount()&&localAccount()!==email){if(sub)await sub.unsubscribe();if(!same())return;sub=null;setLocalAccount(null);}
  const cfg=await api('push/config');if(!same())return;
  if(!cfg.enabled){pwaMsg(cfg.reason||'Server notifications are not configured. Ask your Hydrova administrator.');return;}
  if(Notification.permission==='denied'){pwaMsg('Notifications blocked. Allow them in your browser or phone settings.');return;}
  let opted=localAccount()===email,active=false;
  if(sub&&Notification.permission==='granted'){
   const status=await api('push/status','POST',{endpoint:sub.endpoint});if(!same())return;
   active=status.subscribed;if(active){setLocalAccount(email);opted=true;}
  }
  if(opted&&Notification.permission==='granted'){
   const key=keyBytes(cfg.public_key);
   if(sub?.options?.applicationServerKey&&String(new Uint8Array(sub.options.applicationServerKey))!==String(key)){await sub.unsubscribe();if(!same())return;sub=null;active=false;}
   if(!sub){sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});if(!same())return;active=false;}
   if(!active){await api('push/subscribe','POST',sub.toJSON());if(!same())return;active=true;}
  }
  if(!same())return;
  $('enablePush').disabled=active;$('disablePush').disabled=!sub&&!opted;$('testPush').disabled=!active;
  pwaMsg(active?'Notifications enabled on this device. Your preference is saved.': 'Notifications are off. Tap Enable notifications to subscribe.');
 }catch(e){if(same()){$('enablePush').disabled=false;$('disablePush').disabled=localAccount()!==email;pwaMsg('Could not restore notifications: '+e.message+'. Retry Enable notifications if needed.');}}
}
function syncPush(){if(pushBusy)return pushSync||Promise.resolve();if(pushSync)return pushSync;pushSync=reconcilePush().finally(()=>{pushSync=null;});return pushSync;}
async function togglePush(enable){
 if(pushBusy||!session)return;pushBusy=true;const token=session.token,email=session.email;const same=()=>session?.token===token;
 try{
  // Request permission only for the explicit Enable action, before any asynchronous work.
  const permission=enable?Notification.requestPermission():null;
  if(pushSync)await pushSync;if(!same())return;
  if(enable){
   if(await permission!=='granted')throw new Error('Notification permission was not granted.');
   const reg=await registration(),cfg=await api('push/config');if(!reg||!cfg.enabled)throw new Error('Push not configured.');if(!same())return;
   let sub=await reg.pushManager.getSubscription();const key=keyBytes(cfg.public_key);
   if(sub&&(localAccount()!==email||(sub.options.applicationServerKey&&String(new Uint8Array(sub.options.applicationServerKey))!==String(key)))){await sub.unsubscribe();sub=null;}
   if(!same())return;
   if(!sub)sub=await reg.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});if(!same())return;
   // Record explicit consent before sending; a temporary network error can be retried on reopen.
   setLocalAccount(email);await api('push/subscribe','POST',sub.toJSON());
  }else{
   setLocalAccount(null);const reg=await registration(),sub=await reg?.pushManager.getSubscription();if(!same())return;
   if(sub){try{await api('push/unsubscribe','POST',{endpoint:sub.endpoint});}finally{await sub.unsubscribe();}}
  }
 }catch(e){if(same())pwaMsg(e.message);}finally{pushBusy=false;if(same())await syncPush();}
}
$('enablePush').onclick=()=>togglePush(true);$('disablePush').onclick=()=>togglePush(false);
$('testPush').onclick=async()=>{if(pushBusy||!session)return;pushBusy=true;try{const reg=await registration(),sub=await reg?.pushManager.getSubscription();if(!sub)throw new Error('Enable notifications first.');pwaMsg('Contacting the push service…');await api('push/test-now','POST',{endpoint:sub.endpoint});pwaMsg('Push service accepted the test. Check your notification tray. If missing, check device notification settings and try the local display test.');}catch(e){pwaMsg(e.message);}finally{pushBusy=false;}};
async function pushAfterLogin(){if(pushSync)await pushSync;if(session)await syncPush();}
async function pushBeforeLogout(old){
 // Explicit logout disables this device. Mere app closure or session expiry is not logout.
 if(localAccount()===old.email)setLocalAccount(null);
 try{if(pushSync)await pushSync;if(session)return;const reg=await registration();const sub=await reg?.pushManager.getSubscription();if(sub&&!session){try{await fetch('/api/push/unsubscribe',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+old.token},body:JSON.stringify({endpoint:sub.endpoint})});}catch{}if(!session)await sub.unsubscribe();}}catch{}
}
window.addEventListener('online',()=>{if(session)syncPush();});
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&session)syncPush();});
$('localPushTest').onclick=async()=>{try{if(!pushSupported()||Notification.permission!=='granted')throw new Error('Enable notifications and allow permission first.');const reg=await registration();if(!reg)throw new Error('Notification service worker unavailable.');await reg.showNotification('Hydrova · Phone display test',{body:'Local notification display works if you can see this.',icon:'/static/hydrova-icon-192.png',tag:'local-test'});pwaMsg('Local notification requested. Check your phone notification tray.');}catch(e){pwaMsg(e.message);}};
if(session)pushAfterLogin();
