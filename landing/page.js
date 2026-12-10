const nodes = document.querySelectorAll(".node");
const note = document.getElementById("node-note");
const source = document.getElementById("node-source");
const exampleDirectory = new URL(".", source.href);

for (const node of nodes) {
  node.addEventListener("click", () => {
    for (const other of nodes) {
      other.setAttribute("aria-pressed", String(other === node));
    }
    const { file, line, note: description } = node.dataset;
    note.textContent = description;
    source.href = new URL(file + "#L" + line, exampleDirectory);
    source.firstChild.textContent = file + ":" + line + " ";
  });
}

const copyButton = document.getElementById("copy-command");
copyButton.addEventListener("click", async () => {
  const commands = document.getElementById("commands");
  const label = copyButton.querySelector("span");
  try {
    await navigator.clipboard.writeText(commands.textContent);
    label.textContent = "Copied";
  } catch {
    const range = document.createRange();
    range.selectNodeContents(commands);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    label.textContent = "Selected for copying";
  }
});
