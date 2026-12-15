"""Opt-in Chrome smoke test against the Flask fixture database."""
import os
import subprocess
import threading
from pathlib import Path
import pytest
from werkzeug.serving import make_server
from conftest import BASE_REQUEST, stream

CHECKS = """
<script>
addEventListener("load",()=>{
  let tries=0;
  const timer=setInterval(()=>{
    if(!document.querySelector(".leaflet-container")&&++tries<80)return;
    clearInterval(timer);
  const $=s=>document.querySelector(s);
  const check=(v,name)=>{if(!v) throw Error(name)};
  try{
    check($(".leaflet-container"),"provider");
    check($(".geo-pin"),"markers");
    const day=$("#map-day");
    if(day){
      day.value="2";day.onchange();
      check($("#map-places").textContent.includes("Day 2"),"day filter");
      const mode=$('[aria-label="Travel mode"]');
      mode.value="WALK";mode.onchange();
      check($(".geo-summary a").href.includes("walking"),"mode");
      const stay=Array.from(document.querySelectorAll("[data-place-key]")).find(e=>e.closest("[data-stay]"));
      check(stay,"hotel");stay.click();
      check($(".geo-side h3").innerText.trim()===stay.closest("[data-stay]").querySelector("h4").innerText.trim(),"property");
      check($(".geo-side a").href.includes("destination="),"directions");
    }
    $(".geo-tools button").click();
    check($(".geo-dialog").open,"expand");
    $(".geo-tools button").click();
    check(!$(".geo-dialog").open,"close");
    check(document.documentElement.scrollWidth<=innerWidth+2,"width");
    document.title="MAP_PASS";
  }catch(e){document.title="MAP_FAIL "+e.message;}
  },100);
});
</script>
"""

@pytest.mark.skipif(os.getenv("YATRA_CHROME_TESTS")!="1",reason="Set YATRA_CHROME_TESTS=1 for local Chrome")
@pytest.mark.parametrize("width",[390,1366])
def test_map_chrome(app,client,tmp_path,width):
    chrome=Path(os.environ.get("CHROME_PATH",r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
    if not chrome.exists():
        pytest.skip("Chrome unavailable")
    app.config["MAPS_BROWSER_KEY"]=""
    @app.after_request
    def checks(response):
        if response.mimetype=="text/html":
            response.set_data(response.get_data(as_text=True).replace("</body>",CHECKS+"</body>"))
        return response
    plan=stream(client.post("/api/trips",json=BASE_REQUEST))[1]["plan"]
    server=make_server("127.0.0.1",0,app,threaded=True)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        for path in ["/trips/"+plan["id"],"/destinations/Jaipur"]:
            result=subprocess.run([str(chrome),"--headless","--disable-gpu","--disable-background-networking",
                "--no-first-run","--no-default-browser-check","--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
                "--user-data-dir="+str(tmp_path/"chrome"),f"--window-size={width},850","--virtual-time-budget=10000","--dump-dom",
                f"http://127.0.0.1:{server.server_port}"+path],capture_output=True,timeout=35)
            title=result.stdout.partition(b"<title>")[2].partition(b"</title>")[0]
            assert title==b"MAP_PASS",(path,title,result.stderr[-250:])
    finally:
        server.shutdown()

