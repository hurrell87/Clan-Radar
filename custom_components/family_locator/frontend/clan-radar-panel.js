/* Clan Radar's own full-screen page in the Home Assistant sidebar. Idea and first version by Albert Taylor
   (github.com/Tasumin). It holds the same map card as a dashboard does, sized to the whole screen. */
class ClanRadarPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' }).innerHTML = `<style>
      :host{display:block;height:100vh;height:100dvh;background:#070d18}
      .page{height:100%;box-sizing:border-box;overflow:auto;overscroll-behavior:contain;padding-top:var(--safe-area-inset-top,env(safe-area-inset-top,0px))}
      people-map-card{display:block;height:100%}
    </style><div class="page"></div>`;
  }

  set hass(v) { this._hass = v; this._update(); }
  get hass() { return this._hass; }
  set narrow(v) { this._narrow = v; this._update(); }
  connectedCallback() { this._update(); }
  disconnectedCallback() { clearTimeout(this._retry); }

  _update() {
    if (!this.isConnected || !this._hass) return;
    if (!this._card) {
      // The card loads by itself on every Home Assistant page, but this page can be quicker. Home Assistant also swaps
      // customElements while it starts, so customElements.get() can miss a card that's there: make one and look.
      const card = document.createElement('people-map-card');
      if (typeof card.setConfig !== 'function') {
        clearTimeout(this._retry);
        this._retry = setTimeout(() => this._update(), 100);
        return;
      }
      card.setConfig({ type: 'custom:people-map-card', panel: true });
      this._card = card;
      this.shadowRoot.querySelector('.page').append(card);
    }
    this._card.narrow = this._narrow;
    this._card.hass = this._hass;
  }
}
if (!customElements.get('clan-radar-panel')) customElements.define('clan-radar-panel', ClanRadarPanel);
