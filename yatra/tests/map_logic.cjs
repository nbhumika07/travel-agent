const assert=require("node:assert/strict");
global.window={};require("../static/js/map.js");
const {stops,directions}=window.YatraMap;
const hotel={lat:12,lon:77,name:"Stay"},meal={lat:12.01,lon:77,name:"Meal"};
const plan={days:2,local:{stays:[hotel]}};
const day={day:1,items:[{kind:"meal",venue:meal},{kind:"visit",lat:12.02,lon:77,title:"Museum"},{kind:"visit",lat:null,lon:77}]};
const ps=stops(plan,day);
assert.deepEqual(ps.map(p=>p.name),["Stay","Meal","Museum","Stay"]);
for(const mode of ["DRIVE","WALK","BICYCLE","TRANSIT"]){
  const url=new URL(directions(ps,mode));
  assert.equal(url.searchParams.get("origin"),"12,77");
  assert.equal(url.searchParams.get("waypoints"),"12.01,77|12.02,77");
}
day.items.splice(1,1);
assert.deepEqual(stops(plan,day).map(p=>p.name),["Stay","Meal","Stay"]);
assert.equal(directions([{lat:91,lon:77}],"DRIVE"),undefined);
assert.equal(directions([{lat:null,lon:77}],"DRIVE"),undefined);
console.log("Stop order, edits, directions and coordinate checks passed");


// Exercise the controller with deterministic DOM and Leaflet test doubles.
class Element {
  constructor(){this.children=[];this.style={};this.dataset={};this.value="";}
  append(...items){this.children.push(...items);}
  prepend(item){this.children.unshift(item);}
  before(){}
  after(){}
  replaceChildren(){this.children=[];}
  setAttribute(k,v){this[k]=v;}
  showModal(){this.open=true;}
  close(){this.open=false;}
}
const elements={"map-day":new Element(),"map-places":new Element(),"map-list":new Element()};
const nodes=[];
global.document={body:new Element(),getElementById:id=>elements[id],querySelector:()=>null,
  createElement:tag=>{const e=new Element();nodes.push(e);return e;},createComment:()=>new Element()};
global.innerWidth=390;
global.requestAnimationFrame=fn=>fn();
window.addEventListener=()=>{};
window.google={maps:{Map:class{constructor(){throw Error("Google unavailable");}}}};
let pins=[],lines=0;
const layer=()=>({addTo(){return this;},remove(){},on(event,click){this.click=click;return this;}});
global.L={map:()=>({setView(){return this;},on(){},fitBounds(){},invalidateSize(){}}),tileLayer:layer,divIcon:x=>x,
  marker:(point,opt)=>{const m=layer();pins.push({point,opt,m});return m;},polyline:()=>{lines++;return layer();},
  popup:()=>({setLatLng(){return this;},setContent(){return this;},openOn(){}})};
global.Yatra={escapeHtml:s=>s,api:async path=>path.endsWith("nearby")?
  {items:[{name:"Local agency",lat:12.001,lon:77,id:"agent"},{name:"Outside",lat:15,lon:77,id:"outside"}]}:{routes:[]}};
(async()=>{
  const controller=window.YatraMap.renderTrip({...plan,id:"test",destination:hotel,itinerary:[day]},new Element());
  assert(nodes.some(n=>n.textContent?.includes("OpenStreetMap")));
  assert(pins.some(p=>p.opt.title==="Meal"));
  pins.find(p=>p.opt.title==="Stay").m.click();
  assert(nodes.some(n=>n.textContent==="Get directions"));
  nodes.find(n=>n["aria-label"]==="Category").value="Travel agencies";
  await nodes.find(n=>n.textContent==="Explore nearby").onclick();
  assert(pins.some(p=>p.opt.title==="Local agency"));
  assert(!pins.some(p=>p.opt.title==="Outside"));
  assert(lines>0);
  const mode=nodes.find(n=>n["aria-label"]==="Travel mode");
  mode.value="WALK";mode.onchange();
  assert(nodes.some(n=>n.href?.includes("travelmode=walking")));
  const full=nodes.find(n=>n.textContent==="Expand map");
  full.onclick();assert.equal(full.textContent,"Close map");full.onclick();
  controller.toggle("food",false);
  console.log("Controller checks passed with simulated Google failure and Leaflet");
})().catch(e=>{console.error(e);process.exitCode=1;});


