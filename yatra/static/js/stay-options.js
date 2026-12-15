"use strict";
window.stayOptions = function (parent, stay, plan) {
  const city = [plan.destination.name,plan.destination.country].filter(Boolean).join(", ");
  const query = stay.name + ", " + city;
  const box = document.createElement("div");
  box.className = "stay-options";
  parent.append(box);
  function group(title) {
    const heading = document.createElement("strong");
    heading.textContent = title;
    const links = document.createElement("div");
    box.append(heading,links);
    return links;
  }
  function add(host,label,url) {
    if (!/^https:\/\//i.test(url)) return;
    const a = document.createElement("a");
    Object.assign(a,{href:url,textContent:label,target:"_blank",rel:"noopener noreferrer",className:"text-link"});
    host.append(a);
  }
  const offers=(plan.stayOffers||[]).filter(o=>o.osmId===stay.id && Date.parse(o.expires)>Date.now());
  if(offers.length){
    const quotes=group("Group totals including taxes");
    for(const o of offers) {
      add(quotes,o.provider+" · "+Yatra.money(o.total,o.currency)+" · "+o.terms+" · Checked "+new Date(o.retrieved).toLocaleString(),o.url);
    }
  }
  const direct=group("Search hotel rates");
  const params=new URLSearchParams({ss:query,group_adults:plan.travellers});
  if(plan.startDate && plan.endDate && plan.days>1){
    params.set("checkin",plan.startDate);
    params.set("checkout",plan.endDate);
  }
  add(direct,"Google Hotels","https://www.google.com/travel/hotels?q="+encodeURIComponent(query));
  add(direct,"Booking.com","https://www.booking.com/searchresults.html?"+params);
  const sites=group("Find listings via Google");
  for(const [name,domain] of Object.entries({
    MakeMyTrip:"makemytrip.com",Goibibo:"goibibo.com",Agoda:"agoda.com",
    "Hotels.com":"hotels.com",Expedia:"expedia.com",Cleartrip:"cleartrip.com"
  })){
    const q="site:"+domain+' "'+stay.name+'" '+city;
    add(sites,name,"https://www.google.com/search?"+new URLSearchParams({q}));
  }
  const note=document.createElement("small");
  note.textContent="Check the address, dates and guest count before booking. Search results can include other properties.";
  box.append(note);
};
const tripData=document.getElementById("plan-data");
if(tripData){
  const trip=JSON.parse(tripData.textContent);
  for(const host of document.querySelectorAll("[data-stay-options]")){
    const stay=trip.local?.stays?.find(s=>s.id===host.dataset.stayOptions);
    if(stay)window.stayOptions(host,stay,trip);
  }
}
