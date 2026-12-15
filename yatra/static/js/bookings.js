"use strict";
(() => {
  const plan = JSON.parse(document.getElementById("plan-data").textContent);
  const tabs = document.getElementById("booking-tabs"), grid = document.getElementById("booking-list");
  const summary = document.getElementById("booking-total");
  const endpoint = "/api/trips/" + encodeURIComponent(plan.id);
  const city = [plan.destination.name, plan.destination.country].filter(Boolean).join(", ");
  const route = (plan.origin?.name ? plan.origin.name + " to " : "To ") + city;
  const categories = ["Hotels","Flights","Trains","Buses","Local transport","Attractions","Activities","Restaurants","Travel agencies"];
  const options = new Map();
  let saved = [], active = "Hotels", busy = false;
  const maps = q => "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(q);
  const search = q => "https://www.google.com/search?q=" + encodeURIComponent(q);
  function add(category,p) {
    const name = p.name || p.title;
    if (!name) return;
    const key = category + ":" + (p.id || p.placeId || name);
    options.set(key,{...p,key,category,name});
  }
  for (const p of plan.local?.stays || []) add("Hotels",p);
  for (const p of Object.values(plan.local?.food || {}).flat()) add("Restaurants",p);
  for (const d of plan.itinerary) for (const p of d.items)
    if (p.kind === "visit") add("Attractions",{...p,id:p.placeId || p.title,reason:"Day "+d.day});
  for (const p of plan.recommendations) if (p.type === "activity") add("Activities",p);
  for (const p of plan.alternatives || []) add("Activities",p);
  for (const c of categories.slice(1,5)) add(c,{name:c==="Local transport"?city:route,reason:plan.startDate});
  function node(parent,tag,label,cls) {
    const el = document.createElement(tag);
    if (label) el.textContent = label;
    if (cls) el.className = cls;
    parent.append(el);
    return el;
  }
  function link(parent,label,url) {
    if (!url || !/^https?:\/\//i.test(url)) return;
    try {
      const u = new URL(url);
      if (u.username || u.password) return;
      Object.assign(node(parent,"a",label,"text-link"),{href:u.href,target:"_blank",rel:"noopener noreferrer"});
    } catch {}
  }
  function links(host,p) {
    const q = p.name + ", " + city;
    link(host,"Reservations",p.reservationUrl);
    if (p.link!==p.reservationUrl) link(host,"Saved link",p.link);
    link(host,"Listed website",p.website);
    link(host,"Source",p.url || p.sourceUrl);
    if (p.phone && /^\+?[\d ()-]{6,24}$/.test(p.phone))
      node(host,"a",p.phone,"text-link").href="tel:"+p.phone.replace(/[^+\d]/g,"");
    if (["Activities","Attractions"].includes(p.category)) link(host,"Find tickets",search(q+" official tickets"));
    if (p.category==="Flights") link(host,"Search Google Flights","https://www.google.com/travel/flights?q="+encodeURIComponent("Flights "+p.name+" "+(plan.startDate||"")));
    else if (["Trains","Buses"].includes(p.category)) {
      link(host,"Search routes",search(p.category+" "+p.name+" "+(plan.startDate||"")));
      if (plan.destination.country==="India") link(host,p.category==="Trains"?"Open IRCTC":"Open redBus",p.category==="Trains"?"https://www.irctc.co.in/nget/train-search":"https://www.redbus.in/");
    } else link(host,"Map",maps(p.lat!=null && p.lon!=null?p.lat+","+p.lon:p.category==="Local transport"?"Taxi in "+city:q));
  }
  async function update(entry) {
    if (busy) return;
    busy=true;
    try {
      saved=(await Yatra.api(endpoint+"/bookings",{method:"POST",body:entry})).items;
      render();
      Yatra.toast(entry.remove?"Removed from saved options":"Booking details saved");
    } catch(e) { summary.textContent=e.message; }
    finally {busy=false;}
  }
  function card(p) {
    const row = node(grid,"article","","booking-option");
    node(row,"p",p.category+(p.status?" / "+p.status:""),"venue__type");
    node(row,"h3",p.name,"venue__name");
    node(row,"p",[p.typeLabel,p.distanceKm!=null?p.distanceKm+" km away":null,p.reason,p.fullAddress||p.address,p.amenities?.join(", "),p.cuisine?.join(", "),p.openingHours,p.cost!=null?"Estimate "+Yatra.money(p.cost,plan.budget.currency):null].filter(Boolean).join(" · "),"small muted");
    links(node(row,"div","","trip-tools"),p);
    if(p.category==="Hotels")window.stayOptions(row,p,plan);
    if(p.id && Number.isFinite(p.lat) && Number.isFinite(p.lon)){
      const pin=node(row,"button","Show on map","chip");pin.type="button";
      pin.onclick=()=>{document.getElementById("map-section").scrollIntoView();YatraMap.focus(p.lat,p.lon,p.id);};
    }
    const details=node(row,"details");
    node(details,"summary",p.status?"Edit booking":"Save or track");
    const form=node(details,"form");
    function field(title,type,value,maxLength) {
      const label=node(form,"label",title);
      return Object.assign(node(label,"input"),{type,value:value??"",maxLength});
    }
    const status=node(node(form,"label","Status"),"select");
    for (const v of ["Not booked","Considering","Booked","Not required"]) node(status,"option",v);
    status.value=p.status||"Considering";
    const amount=field("Group cost ("+plan.budget.currency+")","number",p.amount,9);
    amount.min=0;amount.max=100000000;
    const ref=field("Reference","text",p.reference,100);
    const notes=field("Notes","text",p.notes,800);
    const url=field("Direct link (HTTPS)","url",p.link||[p.reservationUrl,p.website,p.url].find(x=>x?.startsWith("https://")),2000);
    const actions=node(form,"div","","trip-tools");
    node(actions,"button","Save","button button--small").type="submit";
    form.onsubmit=e=>{
      e.preventDefault();
      update({key:p.key,name:p.name,category:p.category,status:status.value,reference:ref.value,
        notes:notes.value,link:url.value,amount:amount.value===""?null:+amount.value});
    };
    if (p.status) {
      const remove=node(actions,"button","Unsave","chip");
      remove.type="button";
      remove.onclick=()=>{if(confirm("Remove saved details and reference?")) update({key:p.key,name:p.name,category:p.category,status:p.status,remove:true});};
    }
  }
  function render() {
    tabs.replaceChildren();grid.replaceChildren();
    const booked=saved.filter(p=>p.status==="Booked");
    summary.textContent=booked.length+" booked · Recorded costs "+Yatra.money(booked.reduce((a,p)=>a+(p.amount||0),0),plan.budget.currency)+" · "+booked.filter(p=>p.amount==null).length+" missing prices";
    for(const c of ["Saved",...categories]){
      const btn=node(tabs,"button",c,"chip");
      btn.type="button";btn.setAttribute("aria-pressed",String(c===active));
      btn.onclick=()=>{active=c;render();};
    }
    if(!["Saved","Flights","Trains","Buses"].includes(active)) link(tabs,"Find more",maps(active+" in "+city));
    if(active==="Travel agencies"){
      const btn=node(tabs,"button","Find agencies on OpenStreetMap","chip");
      btn.type="button";
      btn.onclick=async()=>{
        btn.disabled=true;
        try {
          const data=await Yatra.api(endpoint+"/agencies",{method:"POST",body:{}});
          for (const p of data.items) {add("Travel agencies",p);window.YatraMap.include(p);}
          if(active==="Travel agencies") render();
        } catch(e){summary.textContent=e.message;}
        finally{btn.disabled=false;}
      };
    }
    const merged=new Map(options);
    for(const p of saved) merged.set(p.key,{...merged.get(p.key),...p});
    for(const p of merged.values()) if(active==="Saved"?p.status:p.category===active) card(p);
    if(!grid.children.length) node(grid,"p",active==="Saved"?"Save options from any category to compare them here.":"No listings loaded. Try the directory or map search.","muted");
  }
  window.saveMapOption = p => {
    const category=({stays:"Hotels",food:"Restaurants",sights:"Attractions",activities:"Activities",agents:"Travel agencies",transport:"Local transport",shops:"Activities"})[p.group];
    const key=category+":"+p.id;
    if(saved.some(r=>r.key===key))return Yatra.toast("Already saved");
    add(category,p);
    update({key,category,name:p.name,status:"Considering",link:[p.reservationUrl,p.website,p.url].find(u=>u?.startsWith("https://"))||""});
  };
  Yatra.api(endpoint+"/bookings").then(data=>{saved=data.items;render();}).catch(e=>{summary.textContent=e.message;});
})();
