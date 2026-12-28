/* Interactive snow for the sidebar profile block, ported from Claude's snow play.
 * renderFn/physFn below are the captured render and physics modules. The driver follows
 * the captured UI loop: real elapsed time feeds pile growth (also across a hidden tab),
 * physics steps are clamped, and one canvas covers the whole sidebar.
 * No React/vendor bundle or external requests. The only request is same-origin
 * POST /api/snowmen, one per built snowman (a row in snow.snowmen).
 */
(() => {
  'use strict';

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const lerp = (a, b, t) => a + (b - a) * t;

  // 1. Original Render module (Drift, Pile, Grain, Flakes)
  const renderFn = function($lk$,e,t){function n(e,t){e=Math.imul(e,374761393)+Math.imul(t,668265263)|0,e=Math.imul(e^e>>>13,0x4bf19f61);return((e^e>>>16)>>>0)/2**32}function r(t,n,r){t=e((r-t)/(n-t),0,1);return t*t*(3-2*t)}function i(e,t){var i=Math.floor(e),a=n(i,t);return(a+(n(i+1,t)-a)*r(0,1,e-i))*2-1}function a(e,t,i){var a=Math.floor(e),o=Math.floor(t),s=r(0,1,e-a),e=e=>n(a%i,e%i)*(1-s)+n((a+1)%i,e%i)*s,c=e(o);return c+(e(o+1)-c)*r(0,1,t-o)}function o(e){if(!(e<2))return{shape:Math.floor(Math.random()*12),size:Math.sqrt(e)*1.55*2**(.35*(2*Math.random()-1))}}function s(e,t,r,i,{shape:a,size:o}){i=i*o;if(i<1.5)e.fillRect(t,r,i,i);else{e.beginPath();for(var s=0;s<2*Math.PI;s+=.3){o=1;for(var c of[2,3,5])o+=.2/c*Math.sin(c*s+n(a,c)*7);o*=i*.56,e.lineTo(t+Math.cos(s)*o,r+Math.sin(s)*o)}e.fill()}}function c(e,t,n,r,i,a,o){e.beginPath();for(var s=0;s<14;s++){var c=s/14*2*Math.PI,l=r*(1+o*(.26*Math.sin(2*c+i*9)+.2*Math.sin(i*31)*Math.sin(3*c+i*17)));e.lineTo(t+Math.cos(c+a)*l,n+Math.sin(c+a)*l)}e.fill()}var l=1.3,u=1.6;function d(e,t){e=Math.min(1,e/t);return Math.sqrt(e*(2-e))}var f=class{constructor(e,t,n){this.crumbs=[],this.unthrownMass=0,this.clusterSize=6,this.seconds=0,this.width=Math.max(0,Math.floor(e)-6+1);e=Float64Array.from({length:this.width},(e,t)=>Math.min(t,this.width-1-t));this.floor=e.map(e=>1-t+Math.sqrt(t**2-Math.max(0,t-3-e)**2)),this.fullDepth=e.map((e,t)=>10*(.72+(.16*Math.sin(t/31)+.09*Math.sin(t/13+2)+.03*Math.sin(t/5.3)))*d(e,26)),this.depth=this.fullDepth.map(e=>e*n),this.mass=this.depth.slice(),this.loose=new Float64Array(this.width)}fill(){var e=e=>e.reduce((e,t)=>e+t,0);return Math.min(1,e(this.depth)/(e(this.fullDepth)||1))}has(e){return e>=0&&e<this.width}depthAt(e){return this.has(Math.round(e))?this.depth[Math.round(e)]:0}packedDepth(e){return Math.min(this.depth[e],this.mass[e]/3.4)}around(e,t,n){var r=Math.min(this.width,e+t);for(e=Math.max(0,Math.ceil(e-t));e<r;e++)n(e)}cut(e,t,n=0){t=this.depth[e]-Math.max(0,t);if(t<=0)return 0;var r=this.mass[e]*t/this.depth[e];return this.depth[e]-=t,this.mass[e]-=r,this.loose[e]=Math.max(this.loose[e],n),r}pack(e,t){t=Math.max(0,this.depth[e]-Math.max(t,this.packedDepth(e)));return this.depth[e]-=t,t}add(e,t,n){this.depth[e]+=t,this.mass[e]+=t*n}heap(e,t,n,r){var i=e*15/(16*n*r);this.around(t,n,e=>this.add(e,i*(1-((e-t)/n)**2)**2,r))}spray(e,t,n,r){for(this.unthrownMass+=e*.14;this.unthrownMass>=this.clusterSize*l;){var e=Math.random()*2*Math.PI,i=Math.sqrt(Math.random()),a=Math.cos(e)*i,e=Math.sin(e)*i,i=t.vx*(.5+Math.random()*.6)+a*r,s=t.vz*(.4+Math.random()*.8)+e*r,c=o(Math.min(this.clusterSize,2500-this.crumbs.length));c&&this.crumbs.push({...c,x:t.x+a*n,z:t.z+e*n,vx:i*.32,vz:s*.32}),this.unthrownMass-=this.clusterSize*l,this.clusterSize=Math.floor(2+Math.random()**2*13)}}stepCrumbs(t,n){this.seconds+=t,this.crumbs=this.crumbs.filter(r=>{var i=r.z,a=1-((r.x-n.x)**2+(i-n.z)**2)/3600,a=Math.max(0,a)/2,o=u*Math.sin(this.seconds*2.4);r.vx+=(n.vx*a+o-r.vx)*u*t,r.vz+=((n.vz*a-r.vz)*u-780)*t,r.x+=r.vx*t,r.z+=r.vz*t;a=Math.round(r.x);if(this.has(a)&&i<this.floor[a]-8)r.x=a<this.width/2?-4:this.width+3,r.vx*=-.2;else if(this.has(a)&&r.vz<0&&r.z<this.floor[a]+this.depth[a])return this.heap(l*.6,e(a,11,this.width-12),9,1),!1;return r.z>-110})}round(e){var{loose:t,depth:n,mass:r}=this,i=t.findIndex(e=>e>0);if(i<0)return!1;var a=t.findLastIndex(e=>e>0);for(var o=i;o<=a;o++)t[o]=Math.max(0,t[o]-e*4);for(e=Math.round(e*240);e>0;e--)for(o=Math.max(1,i-1);o<=Math.min(a,this.width-3);o++){var s=Math.max(t[o],t[o+1]),c=n[o]>n[o+1]?o:o+1,l=2*o+1-c,u=(n[c]-n[l])*.2*s;u>.05&&(t[l]=Math.max(t[l],s*.9)),r[l]+=this.cut(c,n[c]-u),n[l]+=u}return!0}buildUp(e){e=1-Math.exp(-e/38);for(var t=0;t<this.width;t++)this.add(t,Math.max(0,this.fullDepth[t]-this.depth[t])*e,1)}},p='[class$="-below-cue"] button';function m(e,t,n){return Array.from(e.querySelectorAll(t)).flatMap(e=>{var{x:t,y:r,width:i,height:a}=e.getBoundingClientRect();return i>1&&a>1&&getComputedStyle(e).visibility==="visible"?new DOMRect(t-n.x,r-n.y,i,a):[]})}function h(e){return e.clientHeight-(e.querySelector("[data-cds-dock-leaving]")?.clientHeight??0)}function g(e,t){t=t.getBoundingClientRect(),e=Array.from(e.querySelectorAll("[data-chat-input-container] > [data-notices], [data-chat-input-container] > [data-notices] [data-composer-banner-layer]")).filter(e=>e.textContent&&h(e)>1).map(e=>e.getBoundingClientRect().top),e=Math.min(t.top,...e);return new DOMRect(t.x,e,t.width,t.bottom-e)}function _(e,t,n,r=p){r=m(e,`:is(form, a, button, [role=button], li, p, [data-cds=Banner], [data-cds=Card]):not([data-cds-part=composer-card] *, [data-chat-input-container] > [data-notices] *):not(${r}, ${r} *)`,t);var i=r.filter(e=>e.y+e.height/2<n.y&&e.right>n.x&&e.left<n.x+n.width),a=e=>Math.max(0,...e.map(e=>e.bottom));e=e.scrollHeight>e.clientHeight+1;return{content:r,aboveBox:n.y-a(i),belowContent:e?0:t.height-a(r),recents:void 0}}function v(e,t,n,r=p){var i=m(e.ownerDocument,r,t).at(0);return{..._(e,t,n,r),recents:i&&{left:i.left/t.width,right:i.right/t.width,below:t.height-i.bottom}}}var y=[{at:.04,a:.155,b:.22,c:.135,d:-.2,e:.026,f:.034,g:.22,h:.95,i:.2,j:.006},{at:.335,a:.062,b:.13,c:.075,d:.9,e:.016,f:.012,g:.11,h:.95,i:.1,j:.007},{at:.425,a:.037,b:.06,c:.05,d:.3,e:.008,f:.008,g:.17,h:.8,i:.045,j:.005},{at:.56,a:.006,b:.1,c:.1,d:3,e:0,f:1,g:.24,h:.45,i:.08,j:.07},{at:.795,a:.128,b:.115,c:.2,d:.72,e:.03,f:.027,g:.19,h:1.05,i:.26,j:.005},{at:.972,a:.19,b:.14,c:.16,d:.12,e:-.017,f:.03,g:.13,h:.85,i:.16,j:.009}],b=[{at:.13,a:.27,b:50},{at:.43,a:.28,b:68},{at:.79,a:.33,b:82}];function x(e,t){return t*Math.log(e.reduce((e,n)=>e+Math.exp(n/t),0))}function S(e,t,n){var r=x(b.map(({at:n,a:r,b:i})=>i*(1-((e/t-n)/r)**2)),15),n=(r+(44+4*Math.sin(e/41+.4)+4*Math.sin(e/97+2.6)-r)*.55*(1-n))*n**.8;return n*d(Math.min(e,t-1-e),12+n*1.1)}function C(e,t){return 1.39*(.032+x(y.map(({at:n,a:r,b:i,c:a})=>{n=e/t-n,i=n<0?i:a;return .85*r*Math.exp(-((n/i)**2))}),.011))/.23}function w(e,t,n,r){var i=n.length;for(var a of y){var o=Math.max(0,n[Math.floor(a.at*i)]-t)/r,s=i*(a.at+a.e*Math.sin(o/a.f)-a.d*o),c=a.h/(1+(o/a.i)**3),l=i*a.g,a=i*a.j*(1+o*9),o=Math.min(i,s+l);for(var u=Math.max(0,Math.ceil(s));u<o;u++){var d=1-(u-s)/l;e[u]+=c*d*(.6+.4*d)*Math.min(1,(u-s)/a)}}}function T(e){var t=-1/0;for(var n=e.length-1;n>=0;n--)t=Math.max(t,e[n]);return t}function E(e,t){var n=new Float64Array(e.length);for(i=2;i<n.length;i++)n[i]=2*n[i-1]-n[i-2]+t[i-1];var r=e.map((e,t)=>e+n[t]),t=(e,t)=>(r[t]-r[e])/(t-e),i=new Int32Array(e.length);for(var a=1;a<e.length;a++){var o=a-1;for(;o>0&&t(i[o],o)>t(o,a);)o=i[o];i[a]=o}for(a=e.length-1;a>0;a=i[a]){o=i[a];for(var s=o+1;s<a;s++)e[s]=r[o]+t(o,a)*(s-o)-n[s]}}var D=class{constructor(e,n,r){this.width=e,this.depth=new Float64Array(e),this.fallSpeed=new Float64Array(e),this.cutTo=this.depth.map(()=>1/0);var i=t=>t*(r?.width??0)/e;this.stage=this.depth.map((e,n)=>{e=i(n),n=r?.stage.at(e)??0;return t(n,r?.stage.at(e+1)??n,e%1)}),this.scale=this.depth.map((e,t)=>r?.scale.at(i(t))??1),this.depthByStage=Array.from({length:e},(e,t)=>{e=new Float64Array(33);for(var r=1;r<=32;r++)e[r]=Math.max(e[r-1]+1e-4,n(t,r/32));return e}),this.fullDepth=this.depth.map((e,t)=>this.depthByStage[t][32]),this.roundDugSnow(),this.grow(0)}peak(e=0,t=this.width){return Math.max(1,T(this.fullDepth.subarray(Math.max(0,e),Math.max(0,t))))}scaleToward(t,n,r){var i=1-Math.exp(-n/.04),n=1-Math.exp(-n/r),r=!1;for(var a=0;a<this.width;a++){var o=e(t(a),1e-4,1)-this.scale[a];r||=o>this.scale[a]*.02,this.scale[a]+=o*(o<0?i:n)}r&&this.roundDugSnow()}grow(e){for(var t=0;t<this.width;t++){var n=this.depthByStage[t];this.stage[t]+=(32-this.stage[t])*e;var r=Math.min(31,Math.floor(this.stage[t]));this.depth[t]=this.scale[t]*(n[r]+(n[r+1]-n[r])*(this.stage[t]-r))}}dig(e,t,n){var r=this.depth.subarray(Math.max(0,e-14),Math.max(0,t+14));if(!(n<-14||!r.some(e=>e>Math.max(.5,n-12))))for(r=0;r<this.width;r++){var i=Math.max(e-10-r,r-t-10,0),i=Math.max(0,n-26)+1.5*(Math.hypot(i,9)-9);i<this.depth[r]&&(this.cutTo[r]=Math.min(this.cutTo[r],i))}}spare(e,t,n){for(var r=0;r<this.width;r++){var i=Math.max(0,Math.abs(r-e)-t);this.cutTo[r]=Math.max(this.cutTo[r],n-.9*i)}}caveIn(e,t){var{depth:n,cutTo:r,fallSpeed:i}=this,a=r.findIndex(Number.isFinite);if(a<0)return;var o=r.findLastIndex(Number.isFinite);for(var s=a;s<=o;s++){var c=n[s]-r[s];i[s]+=4200*e;var l=Math.min(c,(170+i[s])*e);l>0&&(t(s,l,n[s],c*.7),n[s]-=l),l>=c&&(r[s]=1/0,i[s]=0)}e=Math.min(this.width-1,o+50);for(t=0;t<144;t++)for(r=Math.max(1,a-50);r<e;r++)n[r]=Math.min(n[r],(n[r-1]+n[r+1])/2+.012);for(e=0;e<this.width;e++)this.lower(e,n[e])}take(e,t){t=Math.min(t,this.depth[e]);return t<=0?0:(this.lower(e,this.depth[e]-t),t)}add(e,t){var n=this.fullDepth[e]*this.scale[e]-this.depth[e];this.stage[e]=32,this.lower(e,this.depth[e]+Math.min(n,t*Math.min(1,n/20)))}roundDugSnow(){E(this.stage,this.fullDepth.map((e,t)=>32/(e*this.scale[t]*24)))}lower(e,t){var n=this.depthByStage[e],r=t/this.scale[e],i=Math.min(31,Math.floor(this.stage[e]));for(;i>0&&n[i]>r;)i--;this.stage[e]=i+Math.max(0,r-n[i])/(n[i+1]-n[i]),this.depth[e]=t}},O=class{constructor(){this.onBox=new D(0,()=>0),this.ground=new D(0,()=>0),this.grains=[],this.groundDepth=0,this.hand={x:0,y:0,vx:0,vy:0,at:0},this.unthrownArea=0}fitBox(e){this.onBox=new D(e,(t,n)=>S(t,e,n),this.onBox)}fitGround(e,t){var n=Math.round(t*.23);if(e!==this.ground.width||n!==this.groundDepth){this.groundDepth=n;let t=Array.from({length:e},(t,n)=>C(n,e));this.ground=new D(e,(e,r)=>n*t[e]*r,this.ground)}}keepWithin({aboveBox:t,belowContent:n,recents:i},a,o){var{onBox:s,ground:c}=this,l=(t-20)/s.peak();s.scaleToward(()=>l,a,10);var u=n<24?0:Math.min(1,(n-12)/c.peak()),d=(i?.left??0)*c.width,f=(i?.right??0)*c.width;t=i?.below??1/0;var p=e((t-12)/c.peak(d,f),0,u);c.scaleToward(e=>p+(u-p)*r(0,220,Math.max(d-e,e-f)),a,o?1/0:20)}grow(t,n){n=e(n-600,0,t);this.onBox.grow(1-Math.exp(-t/360)),this.ground.grow(1-Math.exp(-n/1080))}dig(t,n,r,i,a,o){var{hand:s}=this,c=Math.max(4,r-s.at),l=(t,n)=>c>200?0:t+(e(n/c*1e3,-1500,1500)-t)*(1-Math.exp(-c/30));this.hand={...n,at:r,vx:l(s.vx,n.x-s.x),vy:l(s.vy,n.y-s.y)};r=Math.min(t,n.x),t=Math.max(t,n.x);this.onBox.dig(Math.min(r-i.x,o??1/0),Math.max(t-i.x,o??-1/0),i.y-n.y+(o===void 0?0:14)),this.ground.dig(r,t,a-n.y)}step(e,t,n,r,i){var a=Math.min(e,1/30);this.onBox.caveIn(a,(e,t,r,i)=>this.throw(t,{x:n.x+e,y:n.y-7-r},i)),this.ground.caveIn(a,(e,t,n,i)=>this.throw(t,{x:e,y:r-n},i)),this.grains=this.grains.filter(e=>(e.vx+=(34*Math.sin(e.y/37+t*1.7)-e.vx)*e.drag*a,e.vy+=((26*Math.sin(e.x/43-t)-e.vy)*e.drag+430)*a,e.x+=e.vx*a,e.y+=e.vy*a,e.secondsLeft-=a,e.secondsLeft>0&&!i(e.x,e.y)))}throw(e,t,n){var{hand:r,grains:i}=this,a=Math.hypot(r.vx,r.vy);for(this.unthrownArea+=e*.14;this.unthrownArea>0&&i.length<7e3;){var e=Math.floor(1+Math.random()**3*12),s=.2+Math.random()*.6,c=t.y+Math.random()*n,l=r.vx*s+(t.x-r.x)*1.1+(Math.random()-.5)*70,s=Math.min(0,r.vy)*s-(50+a*.36)*(.25+Math.random()*.75),u=o(e);u&&i.push({...u,x:t.x,y:c,vx:l*.32,vy:s*.32,drag:e<3?4+Math.random()*4:2.2+Math.random()*.5,secondsLeft:.32+Math.random()*.4+Math.random()*.11}),this.unthrownArea-=e*5}this.unthrownArea=Math.min(this.unthrownArea,0)}};return $lk$.e(S,v,s,c,i,r,w,f,n,D,g,a,T,_,O,d)};

  // 2. Original Physics module (Scene, Balls, Snowman, Collapse, Look, Atlas)
  const physFn = function($lk$,e,t,n,r,i,a,o,s,c,l,u){function Z(e){return .55*a(2.5,12,e)+.45*a(10,30,e)}function D(e){return 1+.025*Math.sin(3*e)+.018*Math.sin(5*e+1)}function R(e){return L(e).reduce((e,t)=>e+(t.on?f(t,t.on):0),0)}function d(e){return Math.sqrt(e.mass/1.6/Math.PI)}function Q(e){return e.some(e=>e>K)}function G(e){return!e.carrying&&Math.abs(e.vx)>25}function re(e,t){return e<t+2.25}function p(e,t){var n=158/256;return a(.12,.88,c(e*n,t*n,158))}function f(e,n){var{settled:r=0}=e.z>n.z?e:n;return(d(e)+d(n))*t(.88,.81,r)}function m(e,{edge:t,outline:n}){if(t){e.strokeStyle=t,e.lineJoin="round";for(var r of[13,7])e.lineWidth=r,e.stroke()}n&&(e.strokeStyle=n,e.lineWidth=1.6,e.stroke())}function*h(t){for(let s=2;s--;){if(s)continue;var n=t.flakeScale?.size??1;let c=Math.ceil(10*n),l=2.4*n,u=new OffscreenCanvas(48*c,12*c).getContext("2d");if(!u)return;u.fillStyle=t.flake;for(n=0;n<12;n++){for(var i=0;i<48;i++)r(u,(i+.5)*c,(n+.5)*c,l,n,i/48*2*Math.PI,1);(n+1)%3==0&&(yield)}n=(e,t,n,r,i,a)=>{a=a/(2*Math.PI),r=c*r/l;e.drawImage(u.canvas,Math.floor((a-Math.floor(a))*48)*c,Math.floor(i*12)*c,c,c,t-r/2,n-r/2,r,r)};let{shadeSpread:d=3,grain:f=1}=t;i=(t,n)=>{t=Math.min(1,t*d),n=e((t-n)*5+.2,0,1);return f*n+(1-f)*t};let m=new Uint8Array(65536);for(var a=0;a<m.length;a++)m[a]=p(a%256,Math.floor(a/256))*127,a%8192==0&&(yield);a=new Uint8ClampedArray(65536);for(var o=0;o<16384;o++)a.set(t.ink,o*4),a[o*4+3]=255*t.inkAlpha*i(Math.floor(o/128)/128,o%128/128);let h=new Uint32Array(a.buffer);return{look:t,stampFlake:n,stipple:(e,t,n)=>h[Math.min(127,Math.floor(n*128))*128+m[(t&255)*256+(e&255)]]}}}function C(e,t,n,r){var i=t.map(([e,t])=>r(e,t));e.beginPath();for(let[t,[r,o]]of i.entries()){var a=e=>{var[e,a]=i[(t+e+i.length)%i.length];return[r+(e-r)*n/2,o+(a-o)*n/2]};e.lineTo(...a(-1)),e.quadraticCurveTo(r,o,...a(1))}e.fill()}function T(e,t){if(!e?.settled||!t)return{at:-2,a:1};var n=d(e),r=(n+d(t))*.87,t=(d(t)**2-r**2-n**2)/(2*r*n);return{at:Math.min(-.3,t),a:1-.5*e.settled}}function E(e,t,{stipple:n,look:r}){var i=Math.max(1,Math.ceil(d(e))),o=t?Math.round(d(t)):0,s=t?Math.round(f(t,e)):0;t=T(t,e),r=`${i} ${o} ${s} ${Math.round(t.a*20)} ${r.body}`;var c=w.get(e);if(c?.key===r)return c.canvas;var c=i*4+16,l=new ImageData(c,c),u=new Uint32Array(l.data.buffer);for(var p=0;p<u.length;p++){var m=(p%c-c/2)/2,h=(Math.floor(p/c)-c/2)/2,g=Math.hypot(m/i+.36,h/i-.27),g=.22*a(.92,1.14,g)+.16*a(1.05,1.4,g),_=(h-s+2.5*(1-t.a))/o,_=Math.min(_,t.at+(_-t.at)/t.a),_=Math.hypot(m-o*.2,_*o),_=o?.42*(1-a(1.12,1.34,_/o)):0;u[p]=n(m*2,h*2,.012+Math.max(g,_))}t=new OffscreenCanvas(c,c);return t.getContext("2d")?.putImageData(l,0,0),w.set(e,{key:r,canvas:t}),t}function O(e,t,n,r,i=n.on){u=d(n),i=T(n,i),p=[];e.beginPath();for(f=0;f<2*Math.PI;f+=.15){var a=u*D(f+n.angle),o=Math.sin(f),s=i.at*u-o*a,c=Math.max(0,s)*(1-i.a),l=n.x+Math.cos(f)*a*(1+n.flatness*.35*(1-o)),a=n.z+o*a+c-n.flatness*2.4*(1+o);e.lineTo(l,a),s>-.1*u&&p.push({a:l,b:a})}e.closePath(),e.fillStyle=t.look.body,e.fill();r=E(n,r,t),u=r.width/2;e.save(),e.clip(),m(e,t.look),e.globalAlpha=.82,e.imageSmoothingEnabled=e.getTransform().a!==2,e.drawImage(r,n.x-u/2,n.z-u/2,u,u);var{ink:u,inkAlpha:f}=t.look;e.beginPath();for(var{a:p,b:a}of p)e.lineTo(p,a);e.strokeStyle=`rgb(${u.join(" ")} / ${(.25+f)*(1-i.a)})`,e.lineWidth=1.6,e.stroke(),e.restore()}function k(e,t,n,r){var{middle:i,radius:a,ground:o,secondsLanded:s}=t,t=Math.sign(r);e.beginPath(),e.rect(i-2e3,o+2,4e3,2e3),e.clip(),e.translate(n.a+(t*70+r*Math.min(a,22))*s,n.b-210*s-40*s**2),e.rotate(-t*8*s),e.translate(-n.a,-n.b)}function A(e,t,n,r){e.save();var i=(t,n,i)=>{e.restore(),e.save(),r&&k(e,r,{a:t,b:n},i)},o=t.secondsAsHead-x,s=1-Math.exp(-7*o)*Math.cos(14*o),c=d(t),l={a:.6+(t.gaze.x-.6)*.79,b:t.gaze.z*.79},u=t.x+l.a*c*.25,f=Math.min(c,6+c*.45)*s,p=f*.125*(1-a(0,.12,r?.slumped??0)),m=t.z+c*(.34+.11*l.b);for(let t of[-1,1])i(u+t*c*.32,m,t*S.d),e.fillStyle=g.a,C(e,t<0?_:v,.7,(e,n)=>[u+t*c*.32+e*p,m+n*p]);var h=f*.03,w=t.z+c*(.12*l.b+.02),T=l.a<0?-1:1,E=Math.max(.14,Math.abs(l.a),r?.slumped??0);i(u,w,S.a),e.fillStyle=g.b,C(e,y,.7,(e,t)=>[u+T*e*(e>0?E:1)*h,w+(t+e*(.07+.16*l.b))*h]),i(t.x,t.z-c,S.b),e.globalAlpha=Math.min(1,2*a(.3,.6,t.secondsAsHead));for(var{color:f,corners:D,rounding:O}of t.hasScarf?b:[])e.fillStyle=f,C(e,D,O,(e,n)=>[t.x+e*c,t.z+n*c]);var A=d(n),j=(4.05+A*.37)*s,o=Math.sin(Math.min(1,o/1.9)*Math.PI)*(.3+.27*Math.sin(o*15));for(let t of[-1,1]){let r=.52+(t>0?o:0);s=(e,i=0)=>{var a=.145*(e-.8)+.038*Math.sin(e*9+t);i=r+i+a;return[n.x+t*(A*.85+Math.cos(i)*j*e),n.z+A*.24+Math.sin(i)*j*e]};i(...s(0),t*S.c),e.beginPath(),e.moveTo(...s(0));for(f=1;f<=12;f++)e.lineTo(...s(f/12));e.moveTo(...s(.65)),e.lineTo(...s(.9,.28)),e.strokeStyle=g.c,e.lineWidth=1.75,e.lineCap="round",e.stroke()}e.restore()}function j({drift:e,bank:t},n){return n.depth.map((n,r)=>{var i=Math.max(e.depth[r],t.depth[r]);return i+(7*u(Math.min(r,e.width-1-r),26)-i)*Math.min(1,n/30)+n})}function ee(e,t,{drift:r}){e.fillStyle=t;for(var i of r.crumbs){t=.95*Math.min(1,1+i.z/110);n(e,i.x,i.z,t,i)}}function te(e,n,r,i){var{balls:o,middle:s,radius:c,reach:l,slumped:u}=r,f=Math.min(...o.map(e=>e.z-d(e))),p=Math.max(...o.map(e=>e.z+d(e))),h=a(0,.5,u),c=t(c*2.2,l*.95,h),l=(e,t)=>e/(1+(e/t)**4)**.25,g=t(f,Math.min(f,r.topAt(s-c),r.topAt(s+c))-6,h),u=t(p,r.topAt(s)-3,u**.8),_=[],v=[];for(var y=0;y<=80;y++){var b=a(0,80,y);let e=t(f+.01,p-.01,b);var x=o.flatMap(t=>{var n=d(t)**2-(e-t.z)**2;return n>0?[t.x-Math.sqrt(n),t.x+Math.sqrt(n)]:[]});if(x.length){var S=c*Math.sqrt(1-b**.75),b=t(g,u,b);_.push({a:t(Math.min(...x),s-l(S,Math.max(1,s-4)),h),b}),v.unshift({a:t(Math.max(...x),s+l(S,Math.max(1,i-s-4)),h),b})}}e.beginPath();for(var{a:r,b:i}of[..._,...v])e.lineTo(r,i);e.fillStyle=n.look.body,e.fill(),e.clip(),m(e,n.look);var{ink:n,inkAlpha:r}=n.look,i=e.createLinearGradient(s-c*.2,0,s+c*.3,0);i.addColorStop(0,`rgb(${n.join(" ")} / 0.02)`),i.addColorStop(1,`rgb(${n.join(" ")} / ${r})`),e.globalAlpha=.7,e.fillStyle=i,e.fill()}function ne(e,t,n,r){var{balls:i,middle:a}=n;if(e.save(),e.beginPath(),e.rect(a-2e3,0,4e3,4e3),e.clip(),n.slumped)te(e,t,n,r);else for(var[n,r]of i.entries())O(e,t,r,i.at(n+1),i[n-1]);e.restore()}function M(e,t){for(t of t){var{balls:n}=t,r=n.findIndex(e=>e.secondsAsHead>x);r>0&&A(e,n[r],n[r-1],t)}}function N(e,t,{balls:n,drift:r}){for(var i of n.plops)ne(e,t,i,r.width);for(let r of n.all.toSorted((e,t)=>e.z-t.z))O(e,t,r,n.all.find(e=>e.on===r));for(i of n.all)i.on&&i.secondsAsHead>x&&A(e,i,i.on)}function P(e){return e==="dark"?{flake:"#ffffff",farAlpha:.4,nearAlpha:.67,spray:"#e9e9e8",wisp:"#e9e9e8",clump:"#e7e7e7",body:"#e9e9e8",ink:[139,140,142],inkAlpha:.11}:{flake:"#afbfd2",farAlpha:1,nearAlpha:1,spray:"#eff3f7",wisp:"#eff3f7",clump:"#dde4ee",body:"#f9fbfc",edge:"rgb(179 196 218 / 0.015)",ink:[179,196,218],inkAlpha:.2}}function F(e){return e==="dark"?P(e):{...P(e),flake:"#aac5e6",flakeScale:{size:1.26,speed:1.66,amount:2.2},spray:"#ddeaf9",wisp:"#ddeaf9",clump:"#d8e5f7",body:"#ffffff",outline:"rgb(135 176 229 / 0.05)",ink:[170,201,240],inkAlpha:.3,shadeSpread:2.37,grain:.55}}function I(e,t,n){var r=f(e,t);e.x=t.x+Math.sin(n)*r,e.z=t.z+Math.cos(n)*r,e.vx=0,e.vz=0}function L(e){var t=[e];for(e=e.on;e&&!t.includes(e);e=e.on)t.unshift(e);return t}function ae(e,t){var n=t.map(R);for(i of t){var{settled:r=0}=i;i.settled=r+((i.on??i.carrying?1:0)-r)*14*e}e=t.map(R);for(var[t,i]of t.entries())i.z+=e[t]-n[t]}function oe(e,t,n){for(t of t){var{riding:r,on:i}=t;r&&i?.mass&&t!==n&&r.seconds<1.3?(r.seconds+=e,I(t,i,r.lean*Math.exp(-2.6*r.seconds)*Math.cos(12*r.seconds**2))):t.riding=void 0}}function se(t,n,r,i){t.carried??={lean:Math.atan2(t.x-n.x,t.z-n.z),spin:0};var{carried:a}=t,r=r+(n.carried?.lean??0)*.55;a.spin+=((r-a.lean)*170-a.spin*8)*i,a.lean=e(a.lean+a.spin*i,-.55,.55),I(t,n,a.lean),t.vx=n.vx*.9,t.vz=n.vz}function z(t,n,r,i=0){var a=e=>n.filter(t=>t.on===e&&t!==r);r&&a(r).length&&(r.carrying={held:!0,secondsDown:0});var o=new Set,s=(e,n)=>{for(var r of a(e).filter(e=>!o.has(e)))o.add(r),se(r,e,n,t),s(r,n)};for(var c of n){var{carrying:l}=c;if(!l)continue;var u=c===r,d=l.held&&!u&&Math.hypot(c.vx,c.vz)>1e3,f=!u&&(!!(c.on??c.wedged)||c.grounded);l.held=u,l.secondsDown=f?l.secondsDown+t:0,f&&(c.vx*=Math.exp(-22*t)),d||l.secondsDown>.7||!a(c).length||c.riding?c.carrying=void 0:s(c,e(-c.vx/900,-.2,.2)+(u?i:0))}for(c of n)o.has(c)||(c.carried=void 0)}function ce(e,t,n){var r=e.mass<30?e.mass:e.mass*11*n;e.mass-=r,t.mass+=r,e.x+=(t.vx*.6+(t.x-e.x)*2)*n}function q(e,t){var n=e.length-1;if(t<=0||t>=n)return e[t<=0?0:n];n=t|0;return e[n]+(e[n+1]-e[n])*(t-n)}function J(t,n){var r=t=>t.map((r,i)=>{r=0;for(var a=i-n;a<=i+n;a++)r+=t[e(a,0,t.length-1)];return r/(2*n+1)});return r(r(t))}function Y(e,t){var n=J(e.map((e,n)=>{e=n/t+.42*i(n/t/1.5,3)+5,n=Math.floor(e);return(.4+.6*s(n,11))*Math.sin((e-n)*Math.PI)**.8-.42}),2);return e.map((e,t)=>{var r=.7*i(t/13,21)+.3*i(t/5.5,22);return e+Math.sin(t/19+1.4*Math.sin(t/53))*a(2,24,e)*(2-1.5*a(40,70,e))+n[t]*.6*Math.tanh(e/9)+r*.34*a(0,12,e)})}function X(e){return e.flatMap((t,n)=>{var r=e[(n+1)%e.length];return(Math.hypot(r.x-t.x,r.z-t.z)>3?[.25,.75]:[.5]).map(e=>({x:t.x+(r.x-t.x)*e,z:t.z+(r.z-t.z)*e}))})}function de(t,n){var r=t.length-1,i=J(t,9),o=+!!n,s=[],c=[];for(var l=0;l<=r;l+=Math.min(l,r-l)<24?1:2){var d=Math.min(l,r-l),f=l<r/2?-1:1,p=n?.[l]??0,m=i[e(f<0?34:r-34,0,r)],h=Math.sin(e(t[l]/(m*1.15+1),0,1)**.62*Math.PI),h=f*o*(1-a(0,90,d))*(3*a(3,20,m)+m*.11*h),g=o*Z(m),f=l+f*5.5*g*(1-a(0,46,d)),g=9.5*g*u(d,14),d=g+(o*Z(Math.max(i[l],m*(1-a(0,20,d))))*(5.46+1.76*Math.sin(l/21+1.3*Math.sin(l/67)+1.9)+1.1*Math.sin(l/47+2.4))-g)*a(8,62,d);s.push({x:f+h*.26,z:p+t[l]}),c.push({x:f+h*.06,z:p-Math.min(1,t[l]/2)-d})}t=[...s,...c.toReversed().slice(1,-1)];return n?X(X(t)):t}function fe(e,t){var n=e.length-1,r=0,i=0;return e.map((o,s)=>{o=(e[Math.max(0,s-2)]-e[Math.min(n,s+2)])/4,o=a(-.02,.1,o-t);return r=o>.5?r+1:r*.9,i=Math.max(i*.972,o*(.45+.55*Math.exp(-r/40)))})}function pe(t,{stipple:n},r,{boxFloor:i,pageHeight:s}){var{width:l,height:u}=t;t=new Uint32Array(t.data.buffer).fill(0);var d=r.length-1,f=J(r,7),p=fe(f,i?0:.8),m=i?f.map((t,n)=>Math.max(t,f[e(n,Math.min(26,d),d-26)])):f,h=Float64Array.from({length:u/2},(e,t)=>t*.7+t*t*.009-17*Math.sin(t/13)*Math.exp(-t/60)),g=new Float64Array(r.length),_=new Float64Array(Math.ceil(l/2/23)+1),v=Float64Array.from({length:l/2},(e,t)=>{e=t/23;return Math.floor(e)+a(0,1,e%1)});for(var y=-18;y<u/2-30;y++){s&&o(g.fill(0),y,f,s);var b=(y+30)*2;for(var x=0;x<_.length;x++)_[x]=.54*(c(x,(y+99)/13,4096)-.5);for(x=0;x<l;x+=2){var S=e(x/2-30,0,d),C=m[S];if(y>Math.max(C,r[S])+8)continue;var w=Math.max(0,C-y),T=q(_,v[x/2]),w=q(p,S+(q(h,w)+T*46))/(1+w*w/4500),T=1-a(-10,4+C*(i?.42:.8),y+T*12),S=a(3,26,C)*(.54*Math.max(g[S],w)+.16*T)+.012;for(C=b;C<b+2;C++)for(w=x;w<x+2;w++)t[C*l+w]=n(w,C,S)}}}var W=(function(e,t,n){var r=Math.hypot(e.x-t.x,e.z-t.z);if(!r||r>=n)return 0;var i=(e.x-t.x)/r,r=(e.z-t.z)/r,a=Math.max(0,-e.vx*i-e.vz*r);return e.x=t.x+i*n,e.z=t.z+r*n,e.vx+=a*i,e.vz+=a*r,a});var g={a:"#3d3d3a",b:"#d97757",c:"#3d3d3a"},_=[[-1,.35],[-.25,1.1],[.85,.75],[1,-.45],[.1,-1.05],[-.85,-.7]],v=[[-.85,.85],[.5,1.05],[1.1,-.1],[.4,-1.05],[-.95,-.55]],y=[[28.8,3.3],[22.4,3.4],[19.6,3.5],[12.8,4.3],[.2,4.7],[-3.1,3],[-5,.6],[-4.7,-1.5],[.4,-4.6],[7.2,-3.8],[23.2,-1.8],[28.6,-1]],b=[{color:"#c66146",rounding:.28,corners:[[.14,-.95],[.66,-.9],[.93,-2.08],[.33,-2.21]]},{color:"#d97757",rounding:.47,corners:[[-.85,-.57],[0,-.72],[.86,-.54],[.9,-1],[.05,-1.21],[-.88,-1.04]]}],x=.25,S={a:.55,b:-.35,c:1.35,d:.7,...0};var w=new WeakMap;var ie=class{constructor(e){this.mass=0,this.way=1,this.back=0,this.halfWidth=0,this.height=0,this.depthAhead=0,this.lumpShift=0,this.strain=0,this.jolt=0,this.squash=0,this.drift=e,this.depth=new Float64Array(e.width)}clear(){this.depth.fill(0),this.mass=0,this.height=0,this.halfWidth=0}letGo(){if(this.mass){for(var[e,t]of this.depth.entries())this.drift.add(e,Math.max(0,t-this.drift.depth[e]),1.2);this.clear()}}touch(e,t,n){var r=this.mass>40;if(e.z<(r?-20:-9)||e.z>38){this.letGo();return}if(!r&&-t.z>Math.abs(t.x)*1.5){this.dent(e);return}(e.x-this.back)*this.way<-5&&this.letGo(),this.mass||(this.way=t.x<0?-1:1,this.back=e.x-t.x,this.depthAhead=Math.min(8,this.drift.depthAt(e.x+this.way*8)));t=(e.x-this.back)*this.way;t>0&&this.plow(e,t,Math.min(1100,n))}dent({x:e,z:t}){var{drift:n}=this;n.around(e,11,r=>{this.strain+=2.5*n.pack(r,t+((r-e)/5.6)**4-n.floor[r])}),this.strain>80&&(this.strain=0,n.spray(7,{x:e,z:t+7,vx:0,vz:70},6,40))}plow({x:t,z:n},r,i){var{drift:a,way:o,halfWidth:s,height:c}=this,l=Math.max(0,Math.min(n-7,30-this.mass*.4)),u=0;if(a.around(t,12,e=>{u+=a.cut(e,Math.max(.9,l-a.floor[e])+(e-t)**2*.22)}),this.back=t,this.lumpShift+=r*.16,this.mass+=u*Math.max(0,1-this.mass/1100),!this.mass)return;n=t+o*s*1.8;this.depthAhead+=(Math.min(8,a.depthAt(n+o*4))-this.depthAhead)*r*.03;var d=this.mass*r*.035*e((i-450)/650,0,1)**2;if(this.mass-=d,a.spray(d,{x:t+o*s,z:c,vx:o*i*.6,vz:70+i*.2},4,40),o>0?n>a.width:n<0){n=o>0?a.width:0,d=Math.min(this.mass,r*(3+this.mass/Math.max(8,(n-t)*o)));this.mass-=d,a.spray(d,{x:n+o*10,z:c*.35,vx:o*Math.min(150,30+i/2),vz:0},6,14)}if(this.strain+=u+r*this.mass/250,this.strain>80){n=.3+Math.min(.7,this.mass/900);this.strain=Math.random()*45,this.jolt=1,a.spray(5+n*12,{x:t+o*s*1.4,z:c*.9+1,vx:o*(i*1.15+30),vz:75},3,25)}this.mass<.01&&this.clear()}shape(e){if(this.jolt*=Math.exp(-14*e),this.squash+=(this.jolt-this.squash)*(1-Math.exp(-30*e)),!this.mass)return!1;var{drift:t,way:n}=this,e=Math.min(1,this.mass/30),r=Math.sqrt(this.mass*.2);this.height=(this.depthAhead*.75*e+r)*(1-.1*this.squash),this.halfWidth=(4*e+r*1.25)*(1+.08*this.squash);var i=this.back+n*(2+this.halfWidth);return this.depth.fill(0),t.around(i,this.halfWidth,e=>{var a=Math.max(0,1-Math.abs((e-i)/this.halfWidth)**2.3)**.6,o=(e-i)*n-this.lumpShift,s=Math.abs(Math.sin(o/3.7+Math.sin(o/7.3))),o=Math.abs(Math.sin(o/1.45+1.7*Math.sin(o/4.1))),o=(1.9*s+.8*o-1.5)*Math.min(1,r/7);this.depth[e]=(this.height*a+o*Math.sqrt(a))*u(Math.min(e,t.width-1-e),12)}),this.squash>.01}};var B=class{constructor(t,n,r){this.slumped=0,this.secondsLanded=0,this.fallSpeed=0;var i=t[t.length-1].x-t[0].x,a=e(t[0].vx,-300,300)/9;this.balls=t.map(e=>({...e})),this.middle=e(t[0].x+i+a,44,n.width-44),this.radius=Math.max(...t.map(d)),this.reach=this.radius*3.2,this.drift=n,this.pile=r,this.ground=this.topAt(this.middle)}topAt(e){var n=this.pile.depth[Math.round(e)]||0;return n+t(this.drift.depthAt(e),7,Math.min(1,n/30))}step(e){var{balls:t}=this;if(!this.secondsLanded){if(t[0].z-d(t[0])>this.topAt(t[0].x)+2){this.fallSpeed+=1100*e;for(t of t)t.z-=this.fallSpeed*e;return!0}this.splash()}this.secondsLanded+=e;var e=this.secondsLanded,n=1-(1+7.8*e)*Math.exp(-9*e),t=t.reduce((e,t,n)=>e+d(t)*.85**n,0);return this.heap(t*(n-this.slumped)),this.slumped=n,e<1}splash(){var{middle:e,radius:t}=this;for(var n of[-1,1]){n={x:e+n*t*1.3,z:this.topAt(e)+t*.8,vx:n*520,vz:560};this.drift.spray(t*26,n,8,170)}}heap(e){var{drift:t,pile:n,middle:r,reach:i}=this;t.around(r,i,o=>{var s=e*(1-((o-r)/i)**2)**2*u(Math.min(o,t.width-1-o),40),c=s*a(8,22,n.depth[o]),l=1-a(38,60,t.depth[o]);n.add(o,c),t.add(o,(s-c)*l,.6)})}},V={a:2,b:2},H=class{constructor(e,t){this.seconds=0,this.lean=0,this.atEnd=!1,this.stack=e,this.from={x:t.x,z:t.z},this.giveX=Math.min(V.a*.75,d(t)/2)}isOver(){return this.atEnd||this.seconds>.06}step(t,n,r){var{from:i}=this;this.pointerFrom??=n;var a=n.x-this.pointerFrom.x,n=n.z-this.pointerFrom.z;(this.seconds||Math.abs(a)>V.a||Math.abs(n)>V.b)&&(this.seconds+=t);t=Math.tanh(a/V.a),a=i.x+t*this.giveX;return this.lean=-t*.26,this.atEnd=this.seconds>0&&Math.min(a,r-a)<70,{x:a,z:i.z+e(n,-V.b,V.b)}}},U=5300;var le=class{constructor(e,t){this.all=[],this.plops=[],this.ploppedInHand=!1,this.pushWay=1,this.drift=e,this.pile=t}takeFrom(t){this.all=t.all;var n=this.drift.width-t.drift.width,t=Math.max(1,t.drift.width-80);for(var r of this.all)r.x+=n*e((r.x-40)/t,0,1)}make(e,t,n){e={...e,mass:t,angle:Math.random()*6,flatness:n,secondsAsHead:0,gaze:{x:0,z:0}};return this.all.push(e)>12&&this.burst(this.all[0],0),e}near({x:e,z:t},n){return this.all.findLast(r=>Math.hypot(r.x-e,r.z-t)<d(r)+n)}isSlumpingAt(e){return this.plops.some(t=>Math.abs(t.middle-e)<t.radius*4)}push(e,t){this.pushed=e,this.pushWay=t}hold(e){this.tug=this.tugOn(e),this.held=e,z(0,this.all,e)}isPlanted(e){return e!==this.held&&this.carries(e)}drop(){this.ploppedInHand=!1,this.held&&this.held.mass<20&&this.burst(this.held,0),this.held=void 0}sinkWithPile(e){var t=this.all.map(t=>{var[t]=L(t),n=Math.round(t.x);if(!t.grounded||!this.drift.has(n))return 0;t=Math.min(t.z-d(t),e[n]);return Math.max(0,t-this.pile.depth[n])});for(var[n,r]of this.all.entries())r.z-=t[n]}wobbleHeads(e){for(var t of this.all)t.secondsAsHead&&!t.carried&&!t.riding&&(t.riding={lean:e*.1,seconds:-.36})}followHand(e,t,n){o=this.pushed;if(o){var r=d(o),i=e.z>-20&&e.z<o.z+r+40,r=Math.abs((o.x-e.x)*this.pushWay+10)<r+32;if(!this.held&&o.mass&&o.z>-6&&i&&r)return;this.pushed=void 0}if(this.held||Math.abs(n.x)<=Math.abs(n.z)||e.z<-9)return;var a=Math.sign(n.x),o=this.all.find(r=>{var i=d(r),o=(r.x-t.x)*a;return!r.on&&!this.carries(r)&&r.grounded&&e.z>r.z-i-20&&e.z<r.z+i&&o>0&&o<i+3+Math.abs(n.x)});this.push(o,a)}step(t,n,r){var i=this.all.map(({x:e,z:t})=>({x:e,z:t}));!this.held&&!this.tug?.seconds&&(this.tug=void 0),this.tug??=this.held&&this.tugOn(this.held);var a=this.tug?.step(t,n,this.drift.width)??n,o=Math.ceil(t*240);for(var s=0;s<o;s++)for(var c of this.all)c.mergingInto?.mass?ce(c,c.mergingInto,t/o):c.mass&&(c===this.held||!(c.carried??c.riding))&&(c.mergingInto=void 0,this.move(c,t/o,a,r));this.stepPlops(t);r=this.all.some((e,n)=>e.flatness>.01||!!(e.mergingInto??e.carrying??e.riding)||Math.hypot(e.x-i[n].x,e.z-i[n].z)>t);this.all=this.all.filter(e=>e.mass&&(e.z>-1200||L(e)[0]===this.held)),ae(t,this.all),oe(t,this.all,this.held),z(t,this.all,this.held,this.tug?.lean);for(a of this.all)a.grounded&&this.isPlanted(a)&&this.pile.spare(a.x,d(a)+8,a.z-d(a)-1);for(a of this.all){o=a.on&&!this.carries(a),s=o&&(a.secondsAsHead>0||d(L(a)[0])>=10.5)?Math.min(2.2,a.secondsAsHead+t):0;if(r||=s!==a.secondsAsHead,a.secondsAsHead=s,a.secondsFaceless=a.wedged&&Math.hypot(a.vx,a.vz)<25||o&&!s?(a.secondsFaceless??0)+t:0,a.hasScarf=s>0&&(!!a.on?.on||a.hasScarf),s&&a.on){a.mass+=Math.max(0,a.on.mass*.45-a.mass)*7*t;o=a.z+d(a)/4,s=e((n.x-a.x)/60,-1,1)-a.gaze.x,o=e((n.z-o)/70,-1,1)-a.gaze.z;r||=Math.hypot(s,o)>.02,a.gaze.x+=s*9*t,a.gaze.z+=o*9*t}}return r||this.plops.length>0}countNewSnowman(){var e=this.all.filter(e=>e.secondsAsHead>.5).map(L).find(e=>!e.some(e=>e.counted));for(var t of e??[])t.counted=!0;return!!e}snowmen(){return this.all.filter(e=>e.on&&e.secondsAsHead).map(L)}tugOn(e){var t=this.snowmen().find(t=>t.slice(0,-1).includes(e));return t&&new H(t,e)}stepPlops(e){this.tug?.isOver()&&(this.plop(this.tug.stack),this.tug=void 0);for(var t of this.all.filter(e=>!this.carries(e))){var n=L(t),r=t.on&&t.on!==this.held&&d(t)>d(t.on)*1.2&&t.on.mass>0,t=(t.secondsFaceless??0)>.1;(n.length>3||r||t)&&this.plop(n)}for(t of this.snowmen())this.drift.has(Math.round(t[0].x))||this.plop(t);for(t of this.all.filter(e=>e.mass>=U))t.mass=U,t.grounded&&!this.carries(t)&&this.plop([t]);this.plops=this.plops.filter(t=>t.step(e))}plop(e){e=e.filter(e=>e.mass);e.length&&this.plops.push(new B(e,this.drift,this.pile));for(e of e)e.mass=0,e===this.held&&(this.held=void 0,this.ploppedInHand=!0)}carries(e){return this.all.some(t=>t.on===e)}reachAbove(e){var t=this.all.find(t=>t.carried&&t.on===e);return t?f(e,t)+this.reachAbove(t):d(e)}move(t,n,r,i){var{drift:a}=this,{x:o,z:s}=t,c=d(t),l=t===this.held;if(t.grounded=!1,l){var u=1700/(1+t.mass/600),f=1.7*Math.sqrt(u);t.vx+=((r.x-t.x)*u-t.vx*f)*n,t.vz+=((r.z-t.z)*u-t.vz*f)*n}else if(t===this.pushed){u=1500/(1+t.mass/1500),r=Math.max(0,(r.x-t.x)*this.pushWay+c+3);t.vx+=(this.pushWay*r*u-t.vx*1.8*Math.sqrt(u))*n}else t.vx-=t.vx*.5*n;t.vz-=1500*n,t.x+=t.vx*n,t.z+=t.vz*n,t.flatness*=1-7*n,l&&t.mass<230&&Math.abs(t.z)<26&&a.around(t.x,22,e=>{t.mass+=a.cut(e,a.depth[e]-60*n*(1-((e-t.x)/22)**2),.4)});r=Math.round(t.x);if(a.has(r)&&s>a.floor[r]-3)this.meetDrift(t,r,n,{x:o,z:s});else{let n=this.reachAbove(t)-c,r=({x:t,z:r})=>({x:e(t,11,a.width-12),z:e(r,14-i-n,-14)});u=e=>r(e).x===e.x&&r(e).z===e.z;l&&u(t)&&!u({x:o,z:s})&&Object.assign(t,{x:o,z:s,vx:0,vz:0}),W(t,r(t),c+13)>470&&!l&&!t.carrying&&this.burst(t,0)}this.meetOthers(t,o,n),t.carrying||(t.angle+=(t.x-o)/Math.max(c,6)*(t.grounded?1:.15))}meetDrift(t,n,r,i){var{drift:a}=this,o=d(t),s=t!==this.held,c=Math.abs(t.x-i.x),l=a.floor[n]+a.packedDepth(n)+o-1,i=Math.min(this.pile.depth[n],Math.max(0,i.z-l)+c*1.2),i=l+(t.on?0:i);if(t===this.pushed){l=Math.min(1,a.depthAt(t.x+this.pushWay*(o+2))/7);t.mass+=c*(3-2.2*l)*Math.max(0,1-t.mass/2500)}if(t.z<i){if(t.z=i,t.grounded=!0,G(t)){let e=c*4/o*Math.max(0,1-t.mass/6e3);a.around(t.x,o,n=>{t.mass+=this.pile.take(n,e*(1-((n-t.x)/o)**2))})}if(s&&!t.carrying&&t.vz<-470){this.burst(t,.45);return}if(t.vz=0,s){n=a.floor[Math.min(a.width-1,n+1)]-a.floor[Math.max(0,n-1)];t.vx-=e(t.vx,-90*r,90*r)+n*400*r}}var u=G(t),f=0;a.around(t.x,o,e=>{var n=t.z-Math.sqrt(Math.max(0,o**2-(e-t.x)**2))-a.floor[e];u?f+=a.cut(e,Math.max(.25,n-1),.5):a.pack(e,n+1.5)}),t.vx*=t.mass/(t.mass+f),t.mass+=f}meetOthers(e,t,n){var r=e!==this.held,i=e.on&&e.on!==this.held?this.held:void 0;e.on=void 0;var a=!1;for(var o of this.all){var s=e.x-o.x,c=e.z-o.z,l=Math.hypot(s,c),u=f(e,o);if(!(o===e||o===i||!e.mass||!o.mass||o.carried||o.carrying?.held||o.mergingInto||l>=u||c<-l/2)){if(r&&o!==this.held&&!e.carrying&&!o.carrying&&Math.hypot(e.vx-o.vx,e.vz-o.vz)>470){this.burst(o,0),this.burst(e,0);return}this.shove(e,o,u-l)||(W(e,o,u),a||=r&&c>0,r&&c>.6*l&&!this.carries(o)&&!o.wedged&&(e.x=t-s*6*n,e.vx=0,e.vz=0,e.on=o))}}e.wedged=a&&!e.on&&!e.grounded}shove(e,t,n){var r=e.z-d(e)-(t.z-d(t));if(!(Math.abs(r)<Math.min(d(e),d(t))*.9)||!e.grounded&&!t.grounded)return!1;var r=e.x<t.x?-1:1,i=e.mass>t.mass*3,a=e===this.held||e===this.pushed,o=this.isPlanted(t);if(o&&e===this.pushed&&(this.pushed=void 0),i&&!e.carrying&&!o&&t!==this.held&&e.vx*r<(a?-20:-90))return t.mergingInto=e,t.on=void 0,this.drift.spray(14,{x:t.x,z:t.z+4,vx:e.vx*.6,vz:80},4,45),!0;a=t.mass>e.mass*3?1:t.mass/(e.mass+t.mass),i=i?0:a,i=o===this.isPlanted(e)?i:Number(o),a=Math.min(0,(e.vx-t.vx)*r);return e.x+=r*n*i,t.x-=r*n*(1-i),e.vx-=r*a*i,t.vx+=r*a*(1-i),!0}burst(e,t){var n=d(e);t&&this.drift.heap(e.mass*t,e.x,n*2.1,1.2),this.drift.spray(e.mass*(1-t),{x:e.x,z:e.z+2,vx:e.vx/2,vz:110},n,170),e.mass=0}},ue=class{constructor(e,t){this.pointer={x:0,z:1e3},this.lastPointer=this.pointer,this.hand=this.pointer,this.speed=0,this.gathered=0,this.drift=e,this.pile=t,this.bank=new ie(e),this.balls=new le(e,t)}point(e,t){this.pointer=e,t&&(this.bank.letGo(),this.balls.pushed=void 0,this.hand=e,this.lastPointer=e)}isOverBall(){return!!this.balls.near(this.pointer,0)}ballUnderFinger(){var{x:e,z:t}=this.pointer,n=n=>Math.max(0,Math.hypot(n.x-e,n.z-t)-d(n));return this.balls.all.toSorted((e,t)=>n(e)-n(t)||t.z-e.z).find(e=>n(e)<14)}canGrab(){var{pointer:e,balls:t,drift:n}=this,r=[-20,0,20].some(t=>n.depthAt(e.x+t)>Math.max(1.5,e.z-12));return!!(t.near(e,5)??t.pushed)||e.z>-4&&r}grab(){var{pointer:e,balls:t}=this;this.bank.letGo(),t.hold((t.near(e,5)&&this.ballUnderFinger())??t.pushed??t.make({...e,vx:0,vz:0},.01,0))}step(t,n){var{pointer:r,lastPointer:i,hand:a,drift:o,bank:s,balls:c}=this,t=e(t,.002,1/30),l=r.x-a.x,u={x:l*(s.mass&&l*s.way>0?1-Math.exp(-t/(.008+s.mass/16e3)):1),z:r.z-a.z},i=Math.hypot(r.x-i.x,r.z-i.z)/t;if(this.speed+=(Math.min(1500,i)-this.speed)*20*t,this.lastPointer=r,c.followHand(r,a,u),c.held??c.pushed??(c.ploppedInHand||c.isSlumpingAt(r.x)))s.letGo();else if(!c.near(r,8)){i=Math.ceil(Math.hypot(u.x,u.z)/2);for(var d=1;d<=i;d++){var f={x:u.x/i,z:u.z/i};s.touch({x:a.x+f.x*d,z:a.z+f.z*d},f,this.speed)}}this.gather(u),this.hand={x:a.x+u.x,z:r.z},s.mass>300&&this.speed<600&&this.curl();n=c.step(t,r,n);o.stepCrumbs(t,{...this.hand,vx:e(u.x/t,-900,900),vz:e(u.z/t,-900,900)});r=s.shape(t),t=o.round(t),i=s.mass>0&&Math.abs(l)>.05;return n||r||t||i||o.crumbs.length>0}gather(t){if(Math.abs(t.x)<.05)return;var{pointer:n,drift:r,pile:i,bank:a,balls:o}=this,s=Math.sign(t.x),c=t=>i.depth[e(Math.round(n.x+s*t),0,i.width-1)],r=r.has(n.x)&&n.z>-10&&Math.max(c(12),c(40))>n.z-22,l=o.pushed??o.held??o.near(n,30),u=o.all.some(e=>{var t=(e.x-n.x)*s;return t>0&&t<110&&o.isPlanted(e)});if(l||o.ploppedInHand||o.isSlumpingAt(n.x)||u||!r||this.speed>600||this.gathered*s<0)this.gathered=0;else if(Math.abs(t.z)<=Math.abs(t.x)*1.5&&(this.gathered+=t.x),Math.abs(this.gathered)>=44){t=Math.max(a.mass+40,90+Math.min(110,c(40)*10)),r={x:n.x+s*10,z:c(10)+d({mass:t})+1,vx:s*this.speed,vz:0};o.push(o.make(r,t,1),s),a.clear(),this.gathered=0}}curl(){var{drift:e,bank:t,balls:n}=this,r=2+t.halfWidth,i={x:t.back+t.way*r,z:7.5,vx:t.way*this.speed,vz:0};n.push(n.make(i,t.mass+90,1),t.way),e.around(t.back+t.way*(r-6)/2,(r+6)/2,t=>e.cut(t,.9)),t.clear()}},K=.15;var me=class{constructor(){this.sheet=new OffscreenCanvas(1,1).getContext("2d"),this.shadow=new OffscreenCanvas(1,1).getContext("2d",{willReadFrequently:!0}),this.shade=new ImageData(1,1),this.painted=new Float64Array,this.showing=!1}hasChanged(e,t){return Q(e)?!this.showing||this.isStale(e,t):this.showing}draw(e,t,n,r){var{sheet:i}=this;this.showing=Q(n),i&&this.showing&&(this.isStale(n,r)&&(this.painted=n.slice(),this.repaint(t,n,r)),e.imageSmoothingEnabled=e.getTransform().a!==2,e.drawImage(i.canvas,-30,-30,i.canvas.width/2,i.canvas.height/2))}isStale(e,t){var{painted:n}=this,r=t.boxFloor?K:.75;return e.length!==n.length||e.some((e,t)=>Math.abs(e-n[t])>r)}repaint(e,t,n){var{sheet:r,shadow:i}=this;if(!r||!i)return;var a=t.length+60,o=(Math.ceil((Math.max(...t)+8)/30)+1)*30;if(this.shade.width!==a*2||this.shade.height!==o*2){this.shade=new ImageData(a*2,o*2);for(var{canvas:s}of[r,i])s.width=a*2,s.height=o*2}pe(this.shade,e,t,n),i.putImageData(this.shade,0,0);t=de(Y(t,n.boxFloor?38:68.4),n.boxFloor);r.setTransform(2,0,0,2,60,60),r.globalCompositeOperation="source-over",r.clearRect(-30,-30,a,o),r.beginPath();for(var{x:t,z:n}of t)r.lineTo(t,n);r.fillStyle=e.look.body,r.fill(),r.globalCompositeOperation="source-atop",r.drawImage(i.canvas,-30,-30,a,o),m(r,e.look)}},he=class{constructor(){this.all=[]}step(e,t,n){var r=Math.min(t,.05),t=l(e),n=t>28?a(-.3,1,Math.sin(n*.9)):0;for(n=r*18*n;Math.random()<n;n--){var i=Math.max(0,Math.floor(e.indexOf(t)-Math.random()*16));this.all.push({x:i,z:e[i]+1,vx:22+Math.random()*36,vz:2+Math.random()*12,secondsLeft:.6+Math.random()*1.7,seed:Math.random()})}this.all=this.all.filter(e=>(e.vz-=13*r,e.x+=e.vx*r,e.z+=e.vz*r,e.secondsLeft-=r,e.secondsLeft>0))}draw(e,t,n){e.fillStyle=t;for(var{x:t,z:i,secondsLeft:a,seed:o}of this.all)e.globalAlpha=Math.min(.9,a)*n,r(e,t,i,.54*2**(1.6*o),o*7,a*(o-.5)*8.4,1.3);e.globalAlpha=1}};;(globalThis.__idleCompile??=[]).push(()=>[W]);return $lk$.e(d,F,v,O,N,m,h,re,b,M,me,y,ee,ue,_,he,j)};

  function initModules() {
    let rExp = null;
    renderFn({ e: (...args) => { rExp = args; } }, clamp, lerp);

    const deltas = [2, 1, 1, 1, 1, 2, 3, 1, 3];
    let off = 0;
    const rInjected = deltas.map(d => { off += d; return rExp[off]; });

    let pExp = null;
    physFn({ e: (...args) => { pExp = args; } }, clamp, lerp, ...rInjected);

    return {
      BoxDef: rExp[7],
      Pile: rExp[14],
      drawGrain: rExp[2],
      lookFor: pExp[1],
      drawSnowmen: pExp[4],
      buildAtlas: pExp[6],
      drawPlopFaces: pExp[9],
      Paint: pExp[10],
      drawCrumbs: pExp[12],
      Scene: pExp[13],
      Wisps: pExp[15],
      surface: pExp[16],
    };
  }

  // Same element kinds the captured layout treats as content above the box.
  const CONTENT = ':is(form, a, button, [role=button], li, p)';
  const INTERACTIVE = 'a, button, input, textarea, label, [role=button], [tabindex="0"]';
  const MAX_FLAKES = 4e3;

  // Fire and forget: a lost request only means one uncounted snowman.
  function logSnowman() {
    try {
      fetch('/api/snowmen', {
        method: 'POST', credentials: 'same-origin', keepalive: true,
        headers: { Accept: 'application/json' },
      }).catch(() => {});
    } catch (e) { /* no fetch/keepalive: the snow still works */ }
  }

  function mount() {
    const sidebar = document.querySelector('.sidebar');
    const box = sidebar?.querySelector('.profile-section');
    if (!sidebar || !box) return;

    const M = initModules();
    const canvas = document.createElement('canvas');
    canvas.className = 'profile-snow';
    canvas.setAttribute('aria-hidden', 'true');
    canvas.style.cssText = 'position:absolute;left:0;top:0;pointer-events:none;z-index:4;display:none;';
    sidebar.append(canvas);
    const ctx = canvas.getContext('2d');
    if (!ctx) { canvas.remove(); return; }

    const html = document.documentElement;
    const reduced = matchMedia('(prefers-reduced-motion: reduce)');
    const k = { x: 0, y: 0, width: 0, height: 0 };          // sidebar, client coords
    const p = { x: 0, y: 0, width: 0, height: 0, shape: '' }; // profile box, sidebar coords
    let ceil = 0; // sidebar y that balls may not rise above: bottom of the «Общий чат» nav item
    let K, q, wisps, paint, flakes, gusts, lastGust, L, T, j;
    let theme = '', look = null, tex = null;
    let V = false, P = performance.now(), N = P, F = -Infinity, E = 0, R = 0;
    let held = false, raf = 0, timer = 0, layoutAt = -Infinity, layoutCache = null;

    // Fresh snow: used at start and whenever the sidebar closes.
    function reset() {
      K = new M.Pile();
      q = new M.Scene(new M.BoxDef(0, 0, 0), K.onBox);
      wisps = new M.Wisps();
      paint = new M.Paint();
      flakes = [];
      gusts = [];
      lastGust = undefined;
      L = 0;
      T = new Float64Array();
      p.shape = '';
      j = undefined;
      E = 0;
      R = 0;
      layoutCache = null;
    }
    reset();

    function ensureTheme() {
      const next = html.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
      if (next === theme && tex) return;
      theme = next;
      look = M.lookFor(next);
      const gen = M.buildAtlas(look);
      let step;
      do { step = gen.next(); } while (!step.done);
      tex = step.value || tex;
      paint = new M.Paint();
    }

    function shown() {
      if (html.hasAttribute('data-ny-off')) return false;
      if (sidebar.closest('.chat-layout')?.classList.contains('sidebar-collapsed')) return false;
      if (innerWidth <= 720 && !sidebar.classList.contains('open')) return false;
      const kr = sidebar.getBoundingClientRect();
      const br = box.getBoundingClientRect();
      if (kr.width < 40 || kr.height < 40 || br.width < 40) return false;
      k.x = kr.x; k.y = kr.y; k.width = kr.width; k.height = kr.height;
      p.x = br.x - kr.x; p.y = br.y - kr.y; p.width = br.width; p.height = br.height;
      ceil = ceilingY(kr);
      const shape = `${Math.round(p.width)}`;
      if (shape !== p.shape) {
        p.shape = shape;
        const radius = parseFloat(getComputedStyle(box).borderTopLeftRadius) || 0;
        const def = new M.BoxDef(p.width, radius, q.drift.fill());
        K.fitBox(def.width);
        const { balls } = q;
        q = new M.Scene(def, K.onBox);
        q.balls.takeFrom(balls);
      }
      return true;
    }

    // Lift ceiling, re-measured every frame so resizes and section toggles apply at once.
    // Falls back to the top of the chat list when the «Общий чат» item is hidden.
    function ceilingY(kr) {
      const nav = sidebar.querySelector('.nav-item[data-tab="group"]');
      const list = sidebar.querySelector('#chats-section');
      const nr = nav?.getBoundingClientRect();
      let y = 0;
      if (nr && nr.height > 1) y = nr.bottom - kr.y;
      else if (list) y = list.getBoundingClientRect().top - kr.y;
      return clamp(y, 0, Math.max(0, p.y - 40));
    }

    const reach = (b) => q.balls.reachAbove(b);

    // Keeps free balls (and whatever they carry) below the ceiling.
    function keepUnderCeiling() {
      const lim = p.y - ceil;
      for (const b of q.balls.all) {
        if (!b.mass || b.carried || b.riding) continue;
        const over = b.z + reach(b) - lim;
        if (over > 0) { b.z -= over; if (b.vz > 0) b.vz = 0; }
      }
    }

    // Space above the box, as in the captured layout. The scrolling chat list is
    // treated as background so the pile can grow over it.
    function layout(now) {
      if (layoutCache && now - layoutAt < 250) return layoutCache;
      let bottom = 0;
      for (const part of sidebar.children) {
        if (part === canvas || part === box || part.id === 'chats-section') continue;
        const nodes = part.matches(CONTENT) ? [part, ...part.querySelectorAll(CONTENT)] : part.querySelectorAll(CONTENT);
        for (const el of nodes) {
          const r = el.getBoundingClientRect();
          if (r.width <= 1 || r.height <= 1 || getComputedStyle(el).visibility !== 'visible') continue;
          const top = r.y - k.y, left = r.x - k.x;
          if (top + r.height / 2 < p.y && left + r.width > p.x && left < p.x + p.width) bottom = Math.max(bottom, top + r.height);
        }
      }
      layoutAt = now;
      layoutCache = { aboveBox: p.y - bottom, belowContent: 0, recents: undefined };
      return layoutCache;
    }

    const insideBox = (x, y) => x > p.x && x < p.x + p.width && y > p.y && y < p.y + p.height + 34;
    const origin = () => ({ x: p.x + 3, y: p.y });
    const frost = (t) => clamp((t - N - 3e5) / 33e5, 0, 1);

    function gust(t, at) {
      if (lastGust && at - lastGust.at <= 250) {
        const dx = t.x - lastGust.x, dy = t.y - lastGust.y, dist = Math.hypot(dx, dy);
        if (dist < 14) return;
        const pace = dist / (at - lastGust.at + 1);
        const f = Math.min(1.25, 0.45 + 0.6 * pace) * Math.min(1, 90 / dist);
        gusts.push({ ...t, vx: dx * f, vy: dy * f, strength: 1 });
      }
      lastGust = { ...t, at };
    }

    function wind(x, y) {
      const w = { a: 0, b: 0 };
      for (const g of gusts) {
        const dx = x - g.x, dy = y - g.y;
        if (Math.abs(dx) > 315 || Math.abs(dy) > 315) continue;
        const s = g.strength * Math.exp(-(dx * dx + dy * dy) / (2 * 105 ** 2));
        const curl = (g.vx * dy - g.vy * dx) / 105 ** 2;
        w.a += s * (g.vx - curl * dy);
        w.b += s * (g.vy + curl * dx);
      }
      const n = Math.hypot(1, Math.hypot(w.a, w.b) / 340) / 0.4;
      return { a: w.a / n, b: w.b / n };
    }

    // Sidebar y where a flake meets snow: the drawn pile top over the profile box,
    // the box top beside it. Flakes never fall past it, so none drift through the pile.
    function snowTop(x) {
      if (x < p.x || x > p.x + p.width || !T.length) return p.y;
      const i = clamp(Math.round(x - p.x - 3), 0, T.length - 1);
      return p.y - Math.max(0, (T[i] || 0) - 1);
    }

    function snowfall(dt) {
      const W = k.width, H = Math.max(1, p.y);
      const { size = 1, speed = 1, amount = 1 } = look.flakeScale ?? {};
      const base = Math.min((W * H) / 11e3 * amount, MAX_FLAKES);
      const boost = Math.min(60 / amount, MAX_FLAKES / base);
      const count = Math.round(base * boost ** E);
      const drift = E ** 2 * (62 + 24 * Math.sin(L / 2.3));
      const settle = clamp((L - 600) / 5, 0, 1);
      while (flakes.length < count) {
        flakes.push({ a: Math.random() * W, b: Math.random() * H, c: 0, d: 0, e: Math.random() ** 1.6, f: Math.random() * 7 });
      }
      flakes.length = count;
      for (const fl of flakes) {
        const { e: u, f, b: prevY } = fl;
        const x = fl.a + Math.sin(L * (0.3 + f * 0.04) + f) * (7 + u * 12);
        const w = wind(x, prevY);
        const ease = Math.min(1, (3.5 + u * 2.5) * dt);
        fl.c += (w.a + drift * (0.6 + u) - fl.c) * ease;
        fl.d += (w.b + 30 * E - fl.d) * ease;
        fl.a = (fl.a + fl.c * dt + W) % W;
        fl.b = Math.max(-20, prevY + ((15 + u * 20) * speed + fl.d) * dt);
        fl.x = x;
        if (fl.b >= snowTop(x)) {
          fl.a = Math.random() * W;
          fl.b = -4;
        } else {
          const alpha = (look.farAlpha + u * (look.nearAlpha - look.farAlpha))
            * Math.min(R, settle + (H - fl.b) / (H * 0.4), (fl.b - 44) / 60);
          if (alpha > 0) {
            ctx.globalAlpha = alpha;
            tex.stampFlake(ctx, x, fl.b, (0.92 + u * 0.63) * size, f / 7, L * (f - 3.5) * 0.2);
          }
        }
      }
      ctx.globalAlpha = 1;
    }

    function draw(dt) {
      const dpr = Math.min(2, devicePixelRatio || 1);
      const w = Math.round(k.width * dpr), h = Math.round(k.height * dpr);
      if (canvas.width !== w || canvas.height !== h) { canvas.width = w; canvas.height = h; }
      canvas.style.width = `${k.width}px`;
      canvas.style.height = `${k.height}px`;
      canvas.style.display = 'block';
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, k.width, k.height);
      if (!reduced.matches) snowfall(dt);
      wisps.step(T, dt, L);
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, ceil, k.width, k.height - ceil);
      ctx.clip();
      ctx.transform(1, 0, 0, -1, p.x + 3, p.y);
      M.drawCrumbs(ctx, look.spray, q);
      M.drawSnowmen(ctx, tex, q);
      paint.draw(ctx, tex, T, { boxFloor: q.drift.floor });
      M.drawPlopFaces(ctx, q.balls.plops);
      wisps.draw(ctx, look.wisp, R);
      ctx.restore();
      ctx.fillStyle = look.spray;
      for (const g of K.grains) M.drawGrain(ctx, g.x, g.y, Math.min(1.25, g.secondsLeft * 3), g);
    }

    function updatePointer() {
      const on = V && j !== undefined && q.canGrab();
      canvas.style.pointerEvents = on ? 'auto' : 'none';
      canvas.style.cursor = on ? 'grab' : '';
    }

    function hide() {
      release();
      canvas.style.display = 'none';
      canvas.style.pointerEvents = 'none';
      reset();
    }

    function frame(t) {
      raf = 0;
      const real = Math.max(0, (t - P) / 1000);
      const dt = Math.min(0.25, real);
      P = t;
      const was = V;
      V = shown();
      if (V !== was) N = t;
      if (!V) {
        if (was || canvas.style.display !== 'none') hide();
        timer = setTimeout(schedule, 400);
        return;
      }
      ensureTheme();
      // A hidden tab pauses frames; the first frame back gets the whole gap, so the
      // pile keeps growing while the tab was in the background.
      const grown = was ? real : dt;
      const idle = t - N > (document.hasFocus() ? 72e5 : 18e4);
      E = Math.max(frost(t), E - dt / 4);
      R = clamp(R + (idle ? -dt : dt) / 1.5, 0, 1);
      for (const g of gusts) g.strength *= Math.exp(-dt / 1.05);
      gusts = gusts.filter(g => g.strength > 0.03).slice(-160);

      const moving = q.step(dt, p.height);
      // As in the captured loop: a head that has stood over 0.5 s on a stack with no
      // counted ball is a new snowman; its balls are marked counted, so a third ball
      // or a rebuild from the same balls is not counted again.
      if (q.balls.countNewSnowman()) logSnowman();
      keepUnderCeiling();
      L += grown;
      q.drift.buildUp(grown);
      const before = K.onBox.depth.slice();
      K.keepWithin(layout(t), grown, P - F < 600);
      K.grow(grown, L);
      q.balls.sinkWithPile(before);
      K.step(dt, L, origin(), k.height, insideBox);
      T = M.surface(q, K.onBox);
      draw(dt);
      updatePointer();

      // Full frame rate only while something moves; quiet snowfall runs at ~38 fps,
      // and a long-idle page drops to 2 fps, as in the captured loop.
      const busy = held || gusts.length || K.grains.length || q.drift.crumbs.length
        || q.balls.plops.length || (moving && t - N < 5e3);
      if (idle && R === 0) timer = setTimeout(schedule, 500);
      else if (busy) schedule();
      else timer = setTimeout(schedule, 26);
    }

    function schedule() {
      clearTimeout(timer);
      if (!raf) raf = requestAnimationFrame(frame);
    }

    const local = (e) => ({ x: e.clientX - k.x, y: e.clientY - k.y });
    const blocked = (e) => e.target instanceof Element && !q.isOverBall() && !!e.target.closest(INTERACTIVE);
    const leave = () => { if (!held) j = undefined; };

    function move(e) {
      if (!V || !tex) return;
      const t = local(e);
      let z = p.y - t.y;
      const hold = q.balls.held;
      if (hold) z = Math.min(z, p.y - ceil - reach(hold));
      q.point({ x: t.x - p.x - 3, z }, j === undefined);
      K.dig(j ?? t.x, t, e.timeStamp, origin(), k.height, q.balls.pushed?.x);
      gust(t, e.timeStamp);
      j = t.x;
      updatePointer();
      schedule();
    }

    function release() {
      if (held) {
        held = false;
        html.style.cursor = '';
      }
      q?.balls.drop();
    }

    function down(e) {
      if (!V || e.button !== 0 || j === undefined || blocked(e) || !q.canGrab()) return;
      e.preventDefault();
      release();
      q.grab();
      held = true;
      html.style.cursor = 'grabbing';
      schedule();
    }

    function touchMove(ev) {
      if (ev.touches.length !== 1) return;
      const { clientX, clientY } = ev.touches[0];
      move({ clientX, clientY, timeStamp: ev.timeStamp });
    }

    function touchStart(ev) {
      if (!V || !q.balls.all.length) return;
      release();
      touchMove(ev);
      const under = q.ballUnderFinger();
      if (under && !blocked(ev) && ev.cancelable && ev.touches.length === 1) {
        ev.preventDefault();
        q.balls.hold(under);
      }
    }

    function touchEnd() {
      release();
      leave();
      updatePointer();
    }

    function activity(e) {
      const f = frost(e.timeStamp);
      if (V && f) { E = f; R = 1; schedule(); }
      N = e.timeStamp;
      if (e.type === 'input') F = N;
    }

    const opt = { passive: true };
    sidebar.addEventListener('pointermove', move, opt);
    sidebar.addEventListener('pointerenter', (e) => { leave(); move(e); }, opt);
    sidebar.addEventListener('pointerleave', leave, opt);
    sidebar.addEventListener('touchmove', touchMove, opt);
    sidebar.addEventListener('touchend', touchEnd, opt);
    sidebar.addEventListener('touchcancel', touchEnd, opt);
    sidebar.addEventListener('touchstart', touchStart, { passive: false });
    sidebar.addEventListener('mousedown', down);
    sidebar.addEventListener('input', activity, opt);
    addEventListener('pointermove', (e) => { if (held) (e.buttons ? move(e) : release()); }, opt);
    addEventListener('blur', release, opt);
    addEventListener('mouseup', release, opt);
    addEventListener('pointerup', release, opt);
    for (const type of ['focus', 'keyup', 'pointerdown', 'pointermove', 'wheel']) addEventListener(type, activity, opt);

    const wake = () => schedule();
    new MutationObserver(wake).observe(html, { attributes: true, attributeFilter: ['data-theme', 'data-ny-off'] });
    new MutationObserver(wake).observe(sidebar, { attributes: true, attributeFilter: ['class', 'style'] });
    const layoutEl = sidebar.closest('.chat-layout');
    if (layoutEl) new MutationObserver(wake).observe(layoutEl, { attributes: true, attributeFilter: ['class'] });

    window.__snowScene = {
      getScene: () => q,
      getPile: () => K,
      getBalls: () => q?.balls?.all || [],
      getSurface: () => Array.from(T),
      getFlakes: () => flakes.map(f => ({ x: f.x, y: f.b, top: snowTop(f.x ?? 0) })),
      state: () => ({ visible: V, seconds: L, frost: E, fade: R, flakes: flakes.length, held, ceil,
        canvas: { width: canvas.clientWidth, height: canvas.clientHeight }, box: { ...p }, sidebar: { ...k } }),
    };
    schedule();
  }

  mount();
})();
