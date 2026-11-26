/** Minimal HA custom-panel shell. Full views belong to B9. */
class TivooControlCenter extends HTMLElement {
  set hass(value) {
    this._hass = value;
    this._render();
  }

  set panel(value) {
    this._panel = value;
    this._render();
  }

  connectedCallback() {
    this._render();
  }

  _render() {
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    if (this.shadowRoot.childNodes.length) return;
    const style = document.createElement("style");
    style.textContent = ":host { display: block; padding: 24px; color: var(--primary-text-color); background: var(--primary-background-color); }";
    const title = document.createElement("h1");
    title.textContent = "Tivoo Control Center";
    this.shadowRoot.append(style, title);
  }
}

customElements.define("tivoo-control-center", TivooControlCenter);
