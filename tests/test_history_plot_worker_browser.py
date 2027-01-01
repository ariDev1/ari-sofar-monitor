"""Isolated History rendering test. No Viewer service, API or hardware."""
from pathlib import Path
import re
import os
import unittest

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

FRONTEND = Path(__file__).resolve().parents[1] / "src/ari_sofar/web/frontend"
FIXTURE = """
async count => {
  const history = await import('/static/js/history.js');
  window.chart = history;
  history.setupHistory();
  const {state} = history;
  const epoch = Date.UTC(2027,0,1);
  document.getElementById('history-window').value = '3600';
  state.end = new Date(epoch + 3600000).toISOString();
  state.series = ['l1','l2','l3','total'].map((phase,i) => {
    const channel = 'test_' + phase;
    const points = Array.from({length:count}, (_,j) => ({
      observed_at:new Date(epoch + 1000*j).toISOString(),
      phase, name:channel, series_id:channel, measurement_id:i*count+j+1,
      cycle_id:j, device_id:'fixture', block_id:i, unit:'W',
      value: j === 1800 ? 100+i : 10*(i+1)
    }));
    state.pages.set(channel,points);
    state.samples.push(...points);
    return {phase,channel};
  });
  const start = performance.now();
  window.started = start;
  history.renderPlot();
  return [performance.now()-start,document.querySelectorAll('#history-plot *').length];
}
"""


@unittest.skipUnless(sync_playwright, "Playwright required")
class HistoryPlotTest(unittest.TestCase):
    def test_dense_history(self):
        def serve(route):
            name = route.request.url.split('?')[0].split('/static/')[-1]
            if name == 'http://localhost/':
                html = re.sub(r'<script.*?</script>', '', (FRONTEND / 'index.html').read_text())
                route.fulfill(content_type='text/html', body=html)
            elif name.startswith(('js/', 'css/')) and (FRONTEND / name).is_file():
                route.fulfill(path=FRONTEND / name)
            else:
                route.abort()

        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
            page = browser.new_page()
            page.route("**/*", serve)
            page.goto("http://localhost/")
            elapsed, nodes = page.evaluate(FIXTURE, 3600)
            print(f"History synchronous render {elapsed:.1f} ms, {nodes} nodes")
            self.assertLess(nodes, 500)
            page.wait_for_function("""() => {
              const c = document.querySelector('#history-plot canvas');
              return c && c.width > 300;
            }""", timeout=3500)
            print("Frame ready (ms)", page.evaluate("performance.now()-started"))
            self.assertTrue(page.evaluate("""() => {
              const c = document.querySelector('#history-plot canvas');
              return c.getContext('2d').getImageData(0,0,c.width,c.height).data.some(v=>v);
            }"""))
            updates = page.evaluate("""async () => {
              const timings = [];
              for (let i=0; i<5; i++) {
                const end = Date.parse(chart.state.end) + 1000;
                chart.state.end = new Date(end).toISOString();
                for (const points of chart.state.pages.values()) {
                  const first = points.shift();
                  points.push({...first, observed_at:new Date(end-1000).toISOString()});
                }
                const t = performance.now();
                chart.renderPlot();
                const sync = performance.now()-t;
                while (document.querySelector('#history-plot canvas')?.width <= 300) {
                  if (performance.now()-t > 3000) throw Error('worker timeout');
                  await new Promise(requestAnimationFrame);
                }
                timings.push([Math.round(sync), Math.round(performance.now()-t)]);
              }
              return timings;
            }""")
            print("Live frames [sync, ready] ms", updates)
            self.assertEqual(page.locator('#history-plot canvas').count(), 1)
            page.reload()
            page.evaluate(FIXTURE, 3600)
            page.wait_for_function("document.querySelector('#history-plot canvas')?.width > 300")
            # The isolated spike must be drawn and resolve to its exact stored ID.
            hit = page.evaluate("""() => {
              const svg = document.querySelector('#history-plot');
              const c = svg.querySelector('canvas'), d = svg.dataset;
              const x = +d.plotLeft + d.plotWidth/2, y = +d.plotTop;
              const p = new DOMPoint(x,y).matrixTransform(svg.getScreenCTM());
              const pixel = c.getContext('2d').getImageData(x,y,1,1).data[3];
              svg.dispatchEvent(new MouseEvent('click',{clientX:p.x,clientY:p.y}));
              return [pixel,chart.state.selected.measurement_id];
            }""")
            self.assertGreater(hit[0], 0)
            self.assertEqual(hit[1], 12601)
            page.locator('#history-plot').press('ArrowRight')
            self.assertEqual(page.evaluate("chart.state.selected.measurement_id"), 12602)
            # Supersede an active frame, then reconcile a shifted window and a
            # corrected value. The final image must contain the new point only.
            page.evaluate("""() => {
              chart.state.layerTrend = true;
              chart.renderPlot();
              chart.state.layerTrend = false;
              chart.state.layerTrace = false;
              chart.state.visible = new Set(['l1']);
              const points = chart.state.pages.get('test_l1');
              points.shift();
              points[1799] = {...points[1799], value:50};
              chart.renderPlot();
            }""")
            page.wait_for_function("document.querySelector('#history-plot canvas')?.width > 300")
            self.assertEqual(page.evaluate("""() => {
              const svg = document.querySelector('#history-plot'), d = svg.dataset;
              const ctx = svg.querySelector('canvas').getContext('2d');
              const x = +d.plotLeft + d.plotWidth/2;
              return [0,.25].map(f => ctx.getImageData(x,+d.plotTop+f*d.plotHeight,1,1).data[3]>0);
            }"""), [False, True])
            page.evaluate("""() => {
              chart.state.layerSamples = false;
              chart.state.layerTrace = true;
              chart.state.pages.get('test_l1').splice(1500,600);
              chart.renderPlot();
            }""")
            page.wait_for_function("document.querySelector('#history-plot canvas')?.width > 300")
            self.assertEqual(page.evaluate("""() => {
              const svg = document.querySelector('#history-plot'), d = svg.dataset;
              const c = svg.querySelector('canvas'), ctx = c.getContext('2d');
              return [.25,.5,.75].map(f => ctx.getImageData(+d.plotLeft+f*d.plotWidth,
                0,1,c.height).data.some(v=>v));
            }"""), [True, False, True])
            self.assertEqual(len(page.workers), 1)
            page.evaluate("""() => {
              chart.state.visible.clear();
              chart.renderPlot();
            }""")
            self.assertEqual(page.locator('#history-plot canvas').count(), 0)
            page.add_init_script("window.Worker = undefined")
            page.reload()
            page.evaluate(FIXTURE, 300)
            self.assertEqual(page.locator('#history-plot .history-sample-point').count(), 1200)
            browser.close()


if __name__ == "__main__":
    unittest.main()
