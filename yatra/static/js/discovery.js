"use strict";
const filters = document.getElementById("stay-filters");
if (filters) {
  const [query,kind,km,fit] = filters.querySelectorAll("input,select");
  filters.oninput = () => {
    let count = 0;
    for (const card of document.querySelectorAll("[data-stay]")) {
      const p = card.dataset;
      card.hidden = !card.textContent.toLowerCase().includes(query.value.toLowerCase().trim())
        || (kind.value && kind.value !== p.stay) || +p.km > +km.value || (fit.checked && p.fit !== "1");
      if (!card.hidden) count++;
    }
    filters.querySelector("output").textContent = count + " matching stays";
  };
}

window.enablePlaceSearch = plan => {
  const host = document.getElementById("google-discovery");
  host.innerHTML = '<h2 class="display-2">Discover with Google Maps</h2><div class="trip-tools"><select aria-label="Category"><option>Hotels</option><option>Restaurants</option><option>Cafés</option><option>Guided tours</option><option>Workshops</option></select><button class="chip" type="button">Search nearby</button><select aria-label="Sort results"><option>Review confidence</option><option>Most reviewed</option><option>Highest rating</option></select><label>Minimum rating <select><option value="0">Any</option><option>4</option><option>4.5</option></select></label></div><p class="small muted">Review confidence weights each rating against 100 reviews at the result average. Check prices and availability with the venue.</p><ol aria-live="polite"></ol>';
  const [kind,order,min] = host.querySelectorAll("select");
  const button = host.querySelector("button"), list = host.querySelector("ol");
  let results = [];
  const draw = () => {
    const mean = results.reduce((n,p)=>n+p.rating,0)/(results.length||1);
    const score = p => [(p.rating*p.userRatingCount+100*mean)/(100+p.userRatingCount),p.userRatingCount,p.rating][order.selectedIndex];
    list.replaceChildren();
    for (const p of results.filter(p=>p.rating>=+min.value).sort((a,b)=>score(b)-score(a))) {
      const row = document.createElement("li"), link = document.createElement("a");
      link.href = p.googleMapsURI;
      link.textContent = p.displayName;
      link.target = "_blank"; link.rel = "noopener";
      row.append(link," · "+p.rating+"/5 ("+p.userRatingCount+" reviews) · "+p.formattedAddress+" · Google Maps");
      list.append(row);
    }
    if (!list.children.length) list.textContent = "No reviewed results match.";
  };
  order.onchange = min.onchange = draw;
  kind.onchange = () => { results=[];list.replaceChildren(); };
  button.onclick = async () => {
    button.disabled = kind.disabled = true;
    list.textContent = "Searching Google Maps…";
    results = [];
    try {
      const {Place} = await google.maps.importLibrary("places");
      const {places} = await Place.searchByText({
        textQuery: kind.value+" in "+plan.destination.name+", "+plan.destination.country,
        locationBias:{center:{lat:plan.destination.lat,lng:plan.destination.lon},radius:10000},
        fields:["displayName","formattedAddress","rating","userRatingCount","googleMapsURI"]
      });
      results = places.filter(p=>p.rating && p.userRatingCount && p.googleMapsURI?.startsWith("https://"));
      draw();
    } catch { list.textContent = "Google Places unavailable. See the saved suggestions below."; }
    finally { button.disabled = kind.disabled = false; }
  };
};