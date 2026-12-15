const assert=require("node:assert/strict");
class Element{
  constructor(){this.children=[];}
  append(...nodes){this.children.push(...nodes);}
}
global.window={};
global.document={createElement:()=>new Element(),getElementById:()=>null};
require("../static/js/stay-options.js");
const host=new Element();
window.stayOptions(host,{name:"A & B",id:"osm:n1"},{destination:{name:"Jaipur",country:"India"},days:3,travellers:2,startDate:"2027-01-01",endDate:"2027-01-03"});
const links=host.children[0].children.flatMap(n=>n.children);
assert.equal(links.length,8);
for(const a of links){
 const params=new URL(a.href).searchParams;
 assert.match(params.get("q")||params.get("ss"),/A & B.*Jaipur/);
 if(a.textContent==="Booking.com")assert.equal(params.get("checkout"),"2027-01-03");
}
console.log("Eight hotel searches passed");
