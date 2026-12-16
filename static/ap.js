// The /ap page: read every document in the AP Drive folder, then add the lines
// to the APs tab in one go. Each document is its own request, so a long folder
// never runs into a server time limit, and the page can count progress.

const runButton = document.getElementById("ap-run");
const spin = document.getElementById("ap-spin");
const label = document.getElementById("ap-label");
const statusLine = document.getElementById("ap-status");
const result = document.getElementById("ap-result");

// Documents read at the same time. Enough to be quick, few enough for Gemini's limits.
const PARALLEL = 3;
let spent = 0;

runButton.addEventListener("click", run);

function keepPageOpen(event) {
  event.preventDefault();
  event.returnValue = "";
}

function setBusy(busy) {
  runButton.disabled = busy;
  spin.hidden = !busy;
  label.textContent = busy ? "Importing" : "Import invoices";
  if (busy) window.addEventListener("beforeunload", keepPageOpen);
  else window.removeEventListener("beforeunload", keepPageOpen);
}

async function run() {
  setBusy(true);
  result.hidden = true;
  spent = 0;
  try {
    statusLine.textContent = "Looking in the Drive folder…";
    const folder = await post("/api/ap/documents", {});
    const documents = folder.documents || [];
    if (!documents.length) {
      showResult("The AP folder has no documents to read.", 0, "", false);
      return;
    }
    const lines = new Array(documents.length).fill(null);
    let failed = 0;
    let finished = 0;
    const count = documents.length === 1 ? "1 document" : `${documents.length} documents`;
    const progress = () => {
      statusLine.textContent = `Found ${count}. Read ${finished} of ${documents.length}…`;
    };
    progress();
    let next = 0;
    const worker = async () => {
      while (next < documents.length) {
        const index = next++;
        const doc = documents[index];
        try {
          const data = await post("/api/ap/read", { id: doc.id });
          lines[index] = { name: doc.name, ...data.line };
        } catch (error) {
          console.error(`${doc.name} was not added: ${error.message}`);
          failed++;
        }
        finished++;
        progress();
      }
    };
    await Promise.all(Array.from({ length: Math.min(PARALLEL, documents.length) }, worker));
    const read = lines.filter(Boolean);
    if (spent) console.log(`Gemini, all documents: $${spent.toFixed(4)}`);
    if (!read.length) {
      showResult("Nothing was added to the spreadsheet.", failed, "", false);
      return;
    }
    statusLine.textContent = `Adding ${read.length === 1 ? "1 line" : `${read.length} lines`} to the spreadsheet…`;
    const written = await post("/api/ap/write", { lines: read });
    const total = written.written === 1 ? "1 line" : `${written.written} lines`;
    showResult(`Done. ${total} added to the APs tab.`, failed, written.url, true);
  } catch (error) {
    showResult(error.message, 0, "", false);
  } finally {
    statusLine.textContent = "";
    setBusy(false);
  }
}

async function post(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(300000),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    console.error(`${url} failed (HTTP ${response.status}): ${data.detail || data.error || "no details"}`);
    if (response.status === 401) throw new Error("You were signed out. Reload the page and sign in again.");
    throw new Error(data.error || "Something went wrong.");
  }
  for (const call of data.usage || []) {
    if (call && call.line) console.log(call.line);
    if (call && typeof call.usd === "number") spent += call.usd;
  }
  return data;
}

function showResult(title, failed, url, saved) {
  result.replaceChildren();
  const part = document.createElement("div");
  part.className = "result-part";
  const heading = document.createElement("strong");
  heading.textContent = title;
  part.append(heading);
  if (failed) {
    const note = document.createElement("p");
    note.textContent = failed === 1
      ? "1 document could not be read and was not added."
      : `${failed} documents could not be read and were not added.`;
    part.append(note);
  }
  if (url) {
    const link = document.createElement("a");
    link.href = url;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = "Open the spreadsheet";
    part.append(link);
  }
  result.append(part);
  result.classList.toggle("is-ok", saved && !failed);
  result.classList.toggle("is-warn", !saved || Boolean(failed));
  result.hidden = false;
}
