"use strict";
(() => {
  const form = document.querySelector("#edit-form");
  if (!form) return;
  const plan = JSON.parse(document.getElementById("plan-data").textContent);
  const {startAndWatch,confirmAction,toast} = window.Yatra;
  const calculator = document.getElementById("budget-preview");
  calculator.onsubmit = async event => {
    event.preventDefault();
    const out = calculator.querySelector("output");
    const button = calculator.querySelector("button");
    button.disabled = true;
    try {
      const estimate = await window.Yatra.api("/api/trips/"+plan.id+"/estimate",{
        method:"POST",body:{...Object.fromEntries(new FormData(calculator)),version:plan.version}
      });
      const money = n => window.Yatra.money(n,plan.budget.currency);
      const delta = estimate.total-plan.budget.total;
      out.textContent = money(estimate.total)+" total · "+money(estimate.perPerson)+" per person · "
        +money(estimate.perDay)+" per day · "+(delta?money(Math.abs(delta))+(delta>0?" more":" less"):"same total");
    } catch (error) { out.textContent=error.message; }
    finally { button.disabled=false; }
  };
  document.querySelector('a[href="#edit-plan"]')?.addEventListener("click", () => {
    document.querySelector("#edit-plan").open = true;
  });
  const field = name => form.elements.namedItem(name);
  const value = name => field(name)?.value;
  function options(input, pairs) {
    input.replaceChildren(...pairs.map(([key,text])=>new Option(text,key)));
  }
  function update() {
    const action = value("action");
    for (const label of form.querySelectorAll("[data-for]")) {
      label.hidden = !label.dataset.for.split(" ").includes(action);
      label.querySelector("input,select").disabled = label.hidden;
    }
    const day = plan.itinerary[+value("day")-1];
    field("note").value = day.note || "";
    if (action==="meal") {
      options(field("meal"),day.items.filter(i=>i.kind==="meal").map(i=>[i.title.split(" ")[0].toLowerCase(),i.title]));
      const places = new Map(Object.values(plan.local.food).flat().map(f=>[f.id,f.name]));
      options(field("restaurant"),[...places]);
    }
  }
  field("action").onchange = field("day").onchange = update;
  update();
  async function save(body) {
    if (body.action==="restore" && !await confirmAction("Save version "+body.version+" as a new latest version?",{title:"Restore itinerary",confirmLabel:"Restore"})) return;
    const submit = form.querySelector("button");
    if (submit.disabled) return;
    submit.disabled = true;
    try { await startAndWatch("/api/trips/"+plan.id+"/edit",body,{tripId:plan.id}); }
    catch (err) { submit.disabled = false; toast(err.message,{error:true}); }
  }
  form.onsubmit = event => {
    event.preventDefault();
    const a = value("action");
    const body = {action:a,version:plan.version,day:+value("day")};
    if (["move","duration","remove","replace"].includes(a)) body.key = value("visit");
    if (["move","add"].includes(a)) body.position = +value("position");
    if (["add","optional"].includes(a)) body.key = value("alternative");
    if (a==="replace") body.value = value("alternative");
    if (a==="note") body.value = value("note");
    if (a==="rename") body.value = value("title");
    if (a==="duration") body.minutes = +value("minutes");
    if (a==="start") body.minutes = field("start").valueAsNumber/60000;
    if (a==="stay") body.key = value("stay");
    if (a==="meal") { body.key = value("restaurant"); body.value = value("meal"); }
    save(body);
  };
  document.querySelectorAll("[data-restore]").forEach(b=>b.onclick=()=>save({action:"restore",version:+b.dataset.restore}));
  document.querySelectorAll("[data-pick]").forEach(b=>b.onclick=()=>{
    document.querySelector("#edit-plan").open=true;
    field("action").value="add";
    field("alternative").value=b.dataset.pick;
    update();
    form.scrollIntoView({block:"center"});
    field("day").focus();
  });
})();