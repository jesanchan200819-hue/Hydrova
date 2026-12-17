'use strict';
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
// Network-only: never cache private dashboards, API responses or login tokens.
self.addEventListener('fetch',()=>{});
self.addEventListener('push',event=>{
  let payload={};try{payload=event.data?.json()||{};}catch{}
  const tag=String(payload.tag||'hydrova').slice(0,80);
  const url=tag==='building-notice'?'/#app/notices':(['resident-issue','issue-reply'].includes(tag)?'/#app/issues':tag.startsWith('device-')?'/#app/devices':'/#app/events');
  event.waitUntil(self.registration.showNotification(String(payload.title||'Hydrova').slice(0,120),{body:String(payload.body||'Open Hydrova for an update.').slice(0,300),icon:'/static/hydrova-icon-192.png',badge:'/static/hydrova-badge-96.png',tag,data:{url:url.trim()}}));
});
self.addEventListener('notificationclick',event=>{
  event.notification.close();const target=new URL(event.notification.data?.url||'/',self.location.origin);
  if(target.origin!==self.location.origin)return;
  event.waitUntil((async()=>{for(const client of await self.clients.matchAll({type:'window',includeUncontrolled:true})){if(new URL(client.url).origin===target.origin){await client.navigate(target.href);return client.focus();}}return self.clients.openWindow(target.href);})());
});
