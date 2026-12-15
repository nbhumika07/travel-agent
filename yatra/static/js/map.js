"use strict";
window.YatraMap=(()=>{
  const colors={stays:"#2553ad",sights:"#196046",food:"#b34318",activities:"#76308a",agents:"#a21554",transport:"#41485a",shops:"#77570c"};
  const modes={DRIVE:"driving",WALK:"walking",BICYCLE:"bicycling",TRANSIT:"transit"};
  const valid=p=>p&&Number.isFinite(p.lat)&&Math.abs(p.lat)<=90&&Number.isFinite(p.lon)&&Math.abs(p.lon)<=180;
  const xy=p=>[p.lat,p.lon],ll=p=>({lat:p.lat,lng:p.lon});
  const km=(a,b)=>{
    const t=Math.PI/180;
    return 12742*Math.asin(Math.min(1,Math.sqrt(Math.sin((a.lat-b.lat)*t/2)**2+
      Math.cos(a.lat*t)*Math.cos(b.lat*t)*Math.sin((a.lon-b.lon)*t/2)**2)));
  };
  function directions(points,mode){
    if(!points.length||!points.every(valid)||!modes[mode])return;
    const q=new URLSearchParams({api:1,travelmode:modes[mode],destination:xy(points.at(-1))});
    if(points.length>1)q.set("origin",xy(points[0]));
    if(points.length>2)q.set("waypoints",points.slice(1,-1).map(xy).join("|"));
    return "https://www.google.com/maps/dir/?"+q;
  }
  function stops(plan,d){
    const out=[],hotel=plan.local?.stays?.[0];
    function push(p,group){
      if(!valid(p)||!p.name||out.length&&km(out.at(-1),p)<.003)return;
      out.push({...p,group,day:d.day,num:out.length+1});
    }
    if(plan.days>1)push(hotel,"stays");
    for(const p of d.items){
      if(p.kind==="visit")push({...p,name:p.title,id:p.placeId},"sights");
      else if(p.venue)push({...p.venue,time:p.time},p.kind==="meal"?"food":"stays");
    }
    if(d.day<plan.days&&out.length>1)push(hotel,"stays");
    return out;
  }
  function el(parent,tag,title="",cls=""){
    const n=document.createElement(tag);n.textContent=title;n.className=cls;parent.append(n);return n;
  }
  const btn=(parent,title,onclick)=>Object.assign(el(parent,"button",title,"chip"),{type:"button",onclick});
  function choice(parent,title,items){
    const s=el(parent,"select");s.setAttribute("aria-label",title);
    for(const [k,v] of Object.entries(items))el(s,"option",v).value=k;
    return s;
  }
  function link(parent,title,url){
    if(!/^https?:\/\//i.test(url||""))return;
    try{
      const u=new URL(url);
      if(!u.username&&!u.password)Object.assign(el(parent,"a",title,"text-link"),{href:u.href,target:"_blank",rel:"noopener noreferrer"});
    }catch{}
  }
  function leaflet(node,center){
    node.replaceChildren();
    const map=L.map(node,{scrollWheelZoom:false}).setView(xy(center),12);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png",{maxZoom:19,attribution:"© OpenStreetMap contributors"}).addTo(map);
    map.on("click",()=>map.scrollWheelZoom.enable());
    return {
      pin(p,click){
        const icon=L.divIcon({className:"",iconSize:[27,27],html:'<span class="geo-pin" style="background:'+colors[p.group]+'">'+(p.num||p.group[0].toUpperCase())+'</span>'});
        const m=L.marker(xy(p),{icon,title:p.name}).addTo(map).on("click",click);return ()=>m.remove();
      },
      focus(p){map.setView(xy(p),16);L.popup().setLatLng(xy(p)).setContent(Yatra.escapeHtml(p.name)).openOn(map);},
      fit(ps){if(ps.length)map.fitBounds(ps.map(xy),{padding:[30,30],maxZoom:15});},
      resize:()=>map.invalidateSize(),
      line(points,color,dash){const l=L.polyline(points,{color,weight:4,dashArray:dash?"5 7":null});return on=>on?l.addTo(map):l.remove();}
    };
  }
  function googleMap(node,center){
    const g=google.maps,map=new g.Map(node,{center:ll(center),zoom:12,mapTypeControl:false});
    return {
      google:true,
      pin(p,click){
        const m=new g.Marker({map,position:ll(p),title:p.name,icon:{path:g.SymbolPath.CIRCLE,scale:14,fillColor:colors[p.group],fillOpacity:1,strokeColor:"#fff",strokeWeight:2},
          label:{text:String(p.num||p.group[0].toUpperCase()),color:"#fff",fontSize:"12px"}});
        m.addListener("click",click);return ()=>m.setMap(null);
      },
      focus(p){map.setCenter(ll(p));map.setZoom(16);},
      fit(ps){if(ps.length>1){const b=new g.LatLngBounds();ps.forEach(p=>b.extend(ll(p)));map.fitBounds(b,35);}else if(ps.length)map.setCenter(ll(ps[0]));},
      resize:()=>g.event.trigger(map,"resize"),
      line(points,color,dash){
        const l=new g.Polyline({path:points.map(([lat,lng])=>({lat,lng})),strokeColor:color,strokeOpacity:dash?0:1,strokeWeight:4,
          icons:dash?[{icon:{path:"M 0,-1 0,1",strokeOpacity:1,scale:3},offset:"0",repeat:"12px"}]:[]});
        return on=>l.setMap(on?map:null);
      }
    };
  }
  let current;
  function renderTrip(plan,node){
    const center=plan.destination;
    if(!node)return;
    if(!valid(center)){node.textContent="No confirmed coordinates for this destination.";return;}
    const $=id=>document.getElementById(id);
    const trip=!!plan.id, writable=!!$("bookings");
    const day=$("map-day")||document.createElement("select"),list=$("map-places"),toggle=$("map-list");
    const rows=[],days=new Map(),hidden=new Set();
    function add(p,group){
      if(valid(p)&&p.name&&!rows.some(r=>p.id?r.id===p.id:r.name===p.name&&km(r,p)<.01))rows.push({...p,group});
    }
    for(const d of plan.itinerary){
      const ps=stops(plan,d);days.set(d.day,ps);rows.push(...ps);
    }
    for(const p of plan.local?.stays||[])add(p,"stays");
    for(const p of Object.values(plan.local?.food||{}).flat())add(p,"food");
    for(const p of plan.attractions||[])add(p,"sights");
    for(const p of plan.alternatives||[])add(p,"activities");
    for(const p of plan.recommendations||[])if(["activity","place"].includes(p.type))add({...p,id:p.placeId,name:p.title},"activities");
    const anchor=document.createComment("map"),box=document.createElement("div");node.before(anchor,box);
    const bar=el(box,"div","","trip-tools geo-tools");
    const source=el(bar,"strong","","small");
    const dialog=el(document.body,"dialog","","geo-dialog");
    const original=day.parentElement;
    function expand(on){
      if(on){
        if(node.hidden)toggle.click();
        dialog.append(box);if(trip)bar.prepend(day);dialog.showModal();
      }else{
        dialog.close();anchor.after(box);original?.append(day);
      }
      full.textContent=on?"Close map":"Expand map";requestAnimationFrame(()=>map.resize());
    }
    const full=btn(bar,"Expand map",()=>expand(!dialog.open));
    dialog.oncancel=e=>{e.preventDefault();expand(false);};
    const mode=choice(bar,"Travel mode",modes);mode.value=plan.request?.localMode||"DRIVE";
    const target=choice(bar,"Search around",{city:center.name,selected:"Selected place",other:"Another destination"});
    const query=Object.assign(el(bar,"input"),{type:"search",placeholder:"Place or destination",maxLength:80});
    query.setAttribute("aria-label","Place or destination");
    const categories={"Hotels":"stays","Resorts":"stays","Homestays":"stays","Hostels":"stays","Restaurants":"food","Cafes":"food","Tourist attractions":"sights","Activities":"activities","Shopping":"shops","Travel agencies":"agents","Tour operators":"agents","Airports":"transport","Railway stations":"transport","Bus stations":"transport"};
    const cat=choice(bar,"Category",Object.fromEntries(Object.keys(categories).map(k=>[k,k])));
    const radius=choice(bar,"Search radius",{1:"1 km",3:"3 km",5:"5 km",10:"10 km",25:"25 km",50:"50 km"});radius.value="5";
    const find=btn(bar,"Explore nearby",search);
    query.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();search();}};
    const filter=el(box,"div","","trip-tools geo-tools");
    const checks={};
    for(const [group,c] of Object.entries(colors)){
      const label=el(filter,"label");label.style.borderBottom="3px solid "+c;
      const check=checks[group]=Object.assign(el(label,"input"),{type:"checkbox",checked:true});
      label.append(" "+group);check.onchange=()=>layer(group,check.checked);
    }
    const msg=el(box,"p","","small");msg.setAttribute("role","status");
    const wrap=el(box,"div","","geo-wrap");wrap.append(node);
    const side=el(wrap,"aside","","geo-side"),details=el(side,"div"),summary=el(side,"div","","geo-summary");
    const results=el(side,"details");results.open=innerWidth>650;
    const count=el(results,"summary","Places"),links=el(results,"div","","geo-results");
    let map,selected,origin,extra=[],markers=[],paths=[],epoch=0,serial=0;
    const shown=p=>!hidden.has(p.group)&&(!p.day||!day.value||p.day===+day.value);
    function layer(group,on){
      on?hidden.delete(group):hidden.add(group);
      for(const c of [checks[group],document.querySelector('[data-layer="'+group+'"]')])if(c)c.checked=on;
      draw();
    }
    function draw(){
      markers.forEach(remove=>remove());markers=[];
      links.replaceChildren();list?.replaceChildren();
      const seen=new Set(),visible=[...extra,...rows].filter(shown);
      for(const p of visible){
        const title=(p.day?"Day "+p.day+" · "+p.num+". ":"")+p.name;
        const key=xy(p).join();
        if(!seen.has(key)){seen.add(key);markers.push(map.pin(p,()=>select(p)));}
        btn(links,title,()=>select(p)).style.borderLeft="4px solid "+colors[p.group];
        if(list){
          const li=el(list,"li");btn(li,title,()=>{if(node.hidden)toggle.click();select(p);});
          link(li,"Get directions",directions([p],mode.value));
        }
      }
      count.textContent="Places ("+visible.length+")";
      paths.forEach(p=>p.show(!hidden.has("routes")&&(!day.value||+day.value===p.day)));
    }
    function select(p){
      selected=p;target.value="selected";map.focus(p);
      details.replaceChildren();side.scrollTop=0;el(details,"h3",p.name);
      if(/^https:\/\//.test(p.image))Object.assign(el(details,"img"),{src:p.image,alt:p.name});
      const info=[p.day&&"Day "+p.day,p.time,p.typeLabel||p.type,p.fullAddress||p.address,p.description||p.reason||p.detail,p.openingHours,p.phone,p.source];
      if(p.rating&&p.reviews)info.push(p.rating+"/5 · "+p.reviews+" reviews on Google Maps");
      if(p.group==="stays"){
        const near=rows.filter(a=>a.group==="sights").sort((a,b)=>km(a,p)-km(b,p))[0];
        if(near)info.push(km(near,p).toFixed(1)+" km straight line to "+near.name);
        info.push("Confirm rates and dates with the property.");
      }
      el(details,"p",info.filter(Boolean).join(" · "),"small muted");
      const actions=el(details,"div","","trip-tools");
      link(actions,origin&&origin!==p?"Directions from "+origin.name:"Get directions",directions(origin&&origin!==p?[origin,p]:[p],mode.value));
      link(actions,"Google Maps",p.mapsUrl||"https://www.google.com/maps/search/?api=1&query="+encodeURIComponent(xy(p).join(",")));
      link(actions,"Website",p.website);link(actions,"Reservations",p.reservationUrl);link(actions,"Details",p.url||p.sourceUrl);
      if(p.phone&&/^\+?[\d ()-]{6,24}$/.test(p.phone))el(actions,"a","Call","text-link").href="tel:"+p.phone.replace(/[^+\d]/g,"");
      btn(actions,"Explore nearby",()=>{target.value="selected";query.value="";search();});
      btn(actions,origin===p?"Clear origin":"Use as origin",()=>{origin=origin===p?null:p;select(p);});
      if(writable&&!p.google){
        const stay=plan.local?.stays?.some(a=>a.id===p.id);
        const alternative=plan.alternatives?.some(a=>a.id===p.id);
        if(stay||alternative){
          btn(actions,stay?"Use this stay":"Add to day "+(day.value||1),async()=>{
            try{await Yatra.startAndWatch("/api/trips/"+plan.id+"/edit",{action:stay?"stay":"add",version:plan.version,key:p.id,day:+day.value||1,position:99},{tripId:plan.id});}
            catch(e){msg.textContent=e.message;}
          });
        }
        if(p.id)btn(actions,"Save to trip",()=>window.saveMapOption(p));
      }
      if(trip && p.group==="stays" && !p.google)window.stayOptions?.(details,p,plan);
      if(p.google)loadDetails(p,el(details,"div"));
    }
    async function loadDetails(p,host){
      try{
        const g=p.google;
        await g.fetchFields({fields:["websiteURI","nationalPhoneNumber","photos","attributions"]});
        if(!map.google||selected!==p)return;
        link(host,"Business website",g.websiteURI);el(host,"p",g.nationalPhoneNumber||"");
        for(const a of g.attributions||[])link(host,a.provider,a.providerURI);
        const photo=g.photos?.[0];
        if(photo){
          Object.assign(el(host,"img"),{src:photo.getURI({maxWidth:400}),alt:p.name});
          for(const a of photo.authorAttributions||[])a.uri?link(host,a.displayName,a.uri):el(host,"small",a.displayName);
        }
      }catch{host.textContent="Additional Google details unavailable.";}
    }
    async function search(){
      if(find.disabled)return;
      const id=++serial;
      let around=target.value==="selected"?selected:center;
      if(!around){msg.textContent="Select a marker first.";return;}
      find.disabled=true;msg.textContent="Searching…";
      const kind=cat.value,limit=+radius.value,term=query.value.trim(),other=target.value==="other";
      try{
        if(other){
          if(!term)throw Error("Enter a destination.");
          if(map.google){
            const {Geocoder}=await google.maps.importLibrary("geocoding");
            const result=(await new Geocoder().geocode({address:term})).results[0];
            const loc=result.geometry.location;around={lat:loc.lat(),lon:loc.lng()};
          }else{
            const data=await Yatra.api("/api/destinations/"+encodeURIComponent(term));
            if(!valid(data.place))throw Error("Choose a specific city.");around=data.place;
          }
        }
        let found,provider;
        if(map.google)try{
          const {Place}=await google.maps.importLibrary("places");
          const {places}=await Place.searchByText({textQuery:other?kind:(term?term+" "+kind:kind),locationBias:{center:ll(around),radius:limit*1000},
            fields:["id","displayName","location","formattedAddress","rating","userRatingCount","googleMapsURI","primaryType"]});
          found=places.filter(p=>p.location).map(p=>({id:p.id,name:p.displayName,lat:p.location.lat(),lon:p.location.lng(),address:p.formattedAddress,
            mapsUrl:p.googleMapsURI,rating:p.rating,reviews:p.userRatingCount,google:p,source:"Google Maps",type:p.primaryType}));
          provider="Google Maps";
        }catch{if(other)throw Error("Google Places unavailable for that destination.");}
        if(!found){
          found=(await Yatra.api("/api/maps/nearby",{method:"POST",body:{centre:xy(around),query:other?kind:(term?term+" "+kind:kind).slice(0,80),radius:limit}})).items;
          provider="OpenStreetMap";
        }
        if(id!==serial)return;
        const ids=new Set();
        extra=found.filter(p=>valid(p)&&p.name&&km(around,p)<=limit&&!ids.has(p.id)&&ids.add(p.id))
          .map(p=>({...p,group:categories[kind]})).sort((a,b)=>km(around,a)-km(around,b));
        msg.textContent=extra.length+" within "+limit+" km · "+provider;
        layer(categories[kind],true);results.open=true;map.fit([around,...extra]);
      }catch(e){msg.textContent=e.message||"Search unavailable.";}
      finally{find.disabled=false;}
    }
    async function route(ps,travel){
      if(map.google&&!window.yatraServerRoutes){
        try{
          const {Route}=await google.maps.importLibrary("routes");
          const response=await Route.computeRoutes({origin:ll(ps[0]),destination:ll(ps.at(-1)),
            intermediates:ps.slice(1,-1).map(p=>({location:ll(p)})),travelMode:modes[travel].toUpperCase(),
            computeAlternativeRoutes:ps.length===2,fields:["path","durationMillis","distanceMeters"]});
          if(response.routes.length)return response.routes.map(r=>({geometry:r.path.map(p=>[p.lat(),p.lng()]),km:r.distanceMeters/1000,minutes:r.durationMillis/60000,provider:"Google Routes"}));
        }catch{}
      }
      if(!map.google&&travel!=="DRIVE")return [];
      return (await Yatra.api("/api/maps/route",{method:"POST",body:{points:ps.map(xy),mode:travel,google:!!map.google}})).routes;
    }
    async function calculate(){
      const id=++epoch,travel=mode.value;
      paths.forEach(p=>p.show(false));paths=[];summary.replaceChildren();
      for(const [n,ps] of days){
        if(id!==epoch)return;
        if(ps.length<2)continue;
        const panel=el(summary,"section");panel.dataset.day=n;panel.hidden=!!day.value&&+day.value!==n;
        el(panel,"strong","Day "+n+" · "+modes[travel]);
        const text=el(panel,"p","Calculating…","small");
        const step=travel==="TRANSIT"?1:4;
        for(let i=0;i<ps.length-1;i+=step)link(panel,ps.length<=step+1?"Day directions":"Stops "+(i+1)+"–"+Math.min(ps.length,i+step+1),directions(ps.slice(i,i+step+1),travel));
        let routes=[];
        try{
          if(travel==="TRANSIT"&&ps.length>2){
            const legs=[];
            for(let i=1;i<ps.length;i++){
              if(id!==epoch)return;
              const [leg]=await route(ps.slice(i-1,i+1),travel);
              if(!leg)throw Error();legs.push(leg);
            }
            routes=[{provider:"Google Routes · separate legs",geometry:legs.flatMap(l=>l.geometry),km:legs.reduce((s,l)=>s+l.km,0),minutes:legs.reduce((s,l)=>s+l.minutes,0)}];
          }else routes=await route(ps,travel);
        }catch{}
        if(id!==epoch)return;
        const color=["#175747","#b05014","#3f48a3","#982b6b"][n%4];
        let show=()=>{};
        paths.push({day:n,show:on=>show(on)});
        function display(index){
          const r=routes[index];
          show(false);show=map.line(r?.geometry||ps.map(xy),color,!r);
          show(!hidden.has("routes")&&(!day.value||+day.value===n));
          text.textContent=r?r.km.toFixed(1)+" km · ~"+Math.round(r.minutes)+" min · "+r.provider:"Route unavailable · dashed stop order only";
        }
        display(0);
        if(routes.length>1){
          const alt=choice(panel,"Route alternatives",Object.fromEntries(routes.map((r,i)=>[i,"Route "+(i+1)+" · "+Math.round(r.minutes)+" min"])));
          alt.onchange=()=>display(+alt.value);
        }
      }
    }
    function init(){
      source.textContent=map.google?"Google Maps":"Leaflet · OpenStreetMap";
      draw();map.fit(rows.filter(shown));calculate();
    }
    function fallback(){
      serial++;extra=[];selected=origin=null;details.replaceChildren();target.value="city";
      $("google-discovery")?.replaceChildren();map=leaflet(node,center);init();
    }
    day.onchange=()=>{
      draw();map.fit(rows.filter(shown));for(const b of summary.children)b.hidden=!!day.value&&b.dataset.day!==day.value;
      if(selected?.day&&day.value&&selected.day!==+day.value){selected=null;details.replaceChildren();target.value="city";}
      else if(selected)select(selected);
    };
    mode.onchange=()=>{draw();if(selected)select(selected);calculate();};
    if(toggle)toggle.onclick=()=>{node.hidden=!node.hidden;list.hidden=!node.hidden;toggle.textContent=node.hidden?"Map view":"List view";map.resize();};
    window.addEventListener("maps-auth-failed",()=>{if(map?.google)fallback();});
    if(window.google?.maps?.Map&&!window.yatraGoogleFailed){
      try{map=googleMap(node,center);init();if(trip)window.enablePlaceSearch?.(plan);}catch{fallback();}
    }else fallback();
    current={toggle:layer,focus(lat,lon,id){
      const p=rows.find(p=>id&&p.id===id)||rows.find(p=>p.lat===lat&&p.lon===lon);
      if(!p)return;
      if(node.hidden)toggle.click();
      if(p.day&&day.value&&+day.value!==p.day){day.value=String(p.day);day.onchange();}
      layer(p.group,true);select(p);
    },include(p){add(p,"agents");draw();map.fit(rows.filter(shown));}};
    return current;
  }
  return {renderTrip,renderPlaces:(node,[lat,lon],attractions,name)=>renderTrip({destination:{lat,lon,name},itinerary:[],attractions},node),
    focus:(...args)=>current?.focus(...args),toggle:(...args)=>current?.toggle(...args),include:p=>current?.include(p),directions,stops};
})();
