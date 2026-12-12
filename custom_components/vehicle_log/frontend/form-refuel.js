import { VlForm, html, css, nothing, newId, refuelDerivedKey, parseNum, badNum, intError, toField, fmtDec, fmtInt, todayIso, nowTime, storage } from "./ui.js";
import { LIMITS } from "./ui.js";
import { t as tr, fuelLabel } from "./i18n.js";

const OTHER = "__other";
const LPG = "LPG";
const AMOUNTS = ["total", "price_per_litre", "litres"];

export class VlRefuelForm extends VlForm {
  static properties = {
    ...VlForm.properties,
    _f: { state: true },
    _showTax: { state: true },
    _showComment: { state: true },
    // AI suggestion for a new refuel: {odometer, date, time, fuel_type, litres, price_per_litre, total, petrol_price}
    prefill: { attribute: false },
    // second AI refuel at the same stop: opens the form with both fuels
    prefill2: { attribute: false },
    note: { attribute: false },
    // ids of the pump photos the AI read; saved with the new entries
    photos: { attribute: false },
    // editing a pending AI refuel: photo id -> data URL, or null when it cannot be shown
    _photoUrls: { state: true },
    _zoom: { state: true },
    // "add second fuel": two refuels (e.g. LPG + Pb95) saved together
    _dual: { state: true },
    _f2: { state: true },
  };
  static styles = [
    VlForm.styles,
    css`
      .ai-note {
        display: flex; gap: 8px; align-items: flex-start; padding: 10px 12px; border-radius: 12px; font-size: 14px;
        background: color-mix(in srgb, var(--warning-color, #ffa600) 16%, transparent);
        --mdc-icon-size: 20px;
      }
      .ai-note ha-icon { color: var(--warning-color, #ffa600); flex: none; }
      .ai-note .sub { display: block; color: var(--secondary-text-color, #727272); font-size: 13px; margin-top: 2px; }
      .seg { display: flex; border: 1px solid var(--divider-color, rgba(127, 127, 127, 0.5)); border-radius: 24px; overflow: hidden; }
      .seg button {
        flex: 1; min-width: 0; height: 48px; min-height: 48px; padding: 0 8px; border: 0; border-radius: 0;
        display: flex; align-items: center; justify-content: center; gap: 6px; font-size: 14px; background: transparent;
        --mdc-icon-size: 18px;
      }
      .seg button:focus-visible { outline: 2px solid var(--primary-color, #03a9f4); outline-offset: -2px; }
      .seg button + button { border-left: 1px solid var(--divider-color, rgba(127, 127, 127, 0.5)); }
      .seg button[aria-checked="true"] {
        background: color-mix(in srgb, var(--primary-color, #03a9f4) 22%, transparent);
        color: var(--primary-color, #03a9f4);
      }
      .sec-h {
        display: flex; align-items: center; gap: 8px; margin-top: 4px; padding-bottom: 4px; font-weight: 500;
        border-bottom: 1px solid var(--divider-color, rgba(127, 127, 127, 0.5)); --mdc-icon-size: 20px;
      }
      .sec-h ha-icon { color: var(--secondary-text-color, #727272); }
      .sheet { position: relative; }
      .ai-check {
        display: flex; flex-direction: column; gap: 12px; padding: 12px; border-radius: 12px;
        background: color-mix(in srgb, var(--warning-color, #ffa600) 12%, transparent);
      }
      .ai-check .sec-h { margin-top: 0; }
      .thumbs { display: flex; flex-wrap: wrap; gap: 8px; }
      .thumbs button {
        width: 72px; height: 72px; min-width: 0; min-height: 0; padding: 0; overflow: hidden; border-radius: 8px;
        display: flex; align-items: center; justify-content: center; --mdc-icon-size: 24px;
        color: var(--secondary-text-color, #727272);
      }
      .thumbs img { width: 100%; height: 100%; object-fit: cover; display: block; }
      .thumbs .missing { flex-direction: column; gap: 2px; font-size: 10px; text-align: center; line-height: 1.1; }
      .ai-check .btn.fill { width: 100%; min-height: 48px; height: auto; padding: 8px 16px; border-radius: 24px; white-space: normal; }
      .zoom {
        position: absolute; inset: 0; z-index: 2; display: flex; flex-direction: column;
        background: rgba(0, 0, 0, 0.92);
      }
      .zoom .zoom-bar { display: flex; justify-content: flex-end; padding: 4px; flex: none; }
      .zoom button.ib { color: #fff; }
      .zoom .zoom-img { flex: 1; min-height: 0; display: flex; align-items: center; justify-content: center; padding: 0 8px 8px; }
      .zoom img { max-width: 100%; max-height: 100%; object-fit: contain; }
    `,
  ];

  constructor() {
    super();
    // the second refuel's id, stable for the open form so a retry upserts
    this._newId2 = newId();
    this._photoUrls = {};
    this._zoom = null;
  }

  willUpdate(changed) {
    if (changed.has("entry") || changed.has("prefill") || changed.has("prefill2") || !this._f) this._init();
    if (changed.has("entry")) {
      this._photosLoaded = false;
      this._photoUrls = {};
      this._zoom = null;
    }
    if (!this._photosLoaded && this.hass && this._pending) this._loadPhotos();
  }

  /** A pending AI refuel: not yet checked against its photos. */
  get _pending() {
    return this.editing && this.entry.ai_pending === true;
  }

  /** Fetch the pending entry's photos once; a missing one shows a placeholder. */
  async _loadPhotos() {
    this._photosLoaded = true;
    const ids = Array.isArray(this.entry.photos) ? this.entry.photos : [];
    const entryId = this.entry.id;
    for (const id of ids) {
      let url = null;
      try {
        const r = await this.hass.callWS({ type: "vehicle_log/photo/get", photo_id: id });
        url = `data:${r.content_type};base64,${r.data}`;
      } catch (_err) {
        url = null; // not_found or a broken connection: placeholder
      }
      if (this.entry?.id !== entryId) return;
      this._photoUrls = { ...this._photoUrls, [id]: url };
    }
  }

  /** The two fuels of the dual form, LPG first, or null when a second fuel is not possible. */
  _dualFuels() {
    if (this.editing) return null;
    const own = this._ownFuels;
    // two AI refuels: the pair is exactly their fuels, and only if the vehicle takes both
    const fromAi = Boolean(this.prefill && this.prefill2);
    const fuels = fromAi ? [this.prefill.fuel_type, this.prefill2.fuel_type] : own;
    // two refuels at one stop only make sense with an LPG install: LPG plus petrol
    if (fuels.length !== 2 || !fuels[0] || !fuels[1] || fuels[0] === fuels[1] || !fuels.includes(LPG)) return null;
    if (fromAi && own.length && !fuels.every((f) => own.includes(f))) return null;
    return fuels[1] === LPG ? [fuels[1], fuels[0]] : [...fuels];
  }

  /** Fuels to offer: the vehicle's own, or the whole catalog for a vehicle without any set. */
  get _ownFuels() {
    return this.vehicle?.fuel_types || [];
  }

  _fuelOptions() {
    const own = this._ownFuels;
    if (!own.length) return this.view?.fuel_types || [];
    // an older refuel may hold a fuel the vehicle no longer has; keep it selectable when editing it
    const current = this.entry?.fuel_type;
    return current && !own.includes(current) ? [...own, current] : own;
  }

  _init() {
    const e = this.entry || {};
    const types = this._fuelOptions();
    let fuel = e.fuel_type;
    if (!this.editing) {
      const last = (this.vehicle?.entries || []).find((x) => x.kind === "refuel" && x.fuel_type);
      fuel = [storage.get(`vehicle_log.fuel.${this.vehicle?.id}`), last?.fuel_type].find((x) => x && types.includes(x))
        || types[0] || "";
    }
    const ai = !this.editing && this.prefill ? this.prefill : null;
    if (ai?.fuel_type) fuel = ai.fuel_type;
    const known = !fuel || types.includes(fuel);
    this._order = [];
    this._f = {
      total: toField(e.total),
      price_per_litre: toField(e.price_per_litre),
      litres: toField(e.litres),
      fuel: known ? fuel || "" : OTHER,
      fuel_other: known ? "" : fuel,
      full_tank: this.editing ? Boolean(e.full_tank) : true,
      odometer: toField(e.odometer),
      date: e.date || todayIso(),
      time: e.time || nowTime(),
      tax_pct: toField(e.tax_pct),
      comment: e.comment || "",
      petrol_price: toField(e.petrol_price),
      petrol_only: Boolean(e.petrol_only),
    };
    if (ai) {
      for (const k of [...AMOUNTS, "odometer", "petrol_price"]) {
        if (ai[k] !== null && ai[k] !== undefined) this._f[k] = toField(ai[k]);
      }
      if (ai.date) this._f.date = ai.date;
      if (ai.time) this._f.time = ai.time;
      // an untouched complete triple would be sent as-is; let the backend derive the price
      if (AMOUNTS.every((k) => parseNum(this._f[k]) !== null)) this._f.price_per_litre = "";
    }
    this._showTax = Boolean(e.tax_pct);
    this._showComment = Boolean(e.comment);
    this._order2 = [];
    this._f2 = { total: "", price_per_litre: "", litres: "", fuel: "" };
    this._dual = false;
    const pair = ai && this.prefill2 ? this._dualFuels() : null;
    // the vehicle cannot take two fuels in one form: tell the user what was left out
    this._extraNote = ai && this.prefill2 && !pair
      ? tr("ai_second_refuel", {
          fuel: this.prefill2.fuel_type || "?",
          litres: this.prefill2.litres ?? "?",
          total: this.prefill2.total ?? "?",
        })
      : "";
    if (pair) {
      // put each AI refuel in the section of its fuel; LPG goes first
      const [a, b] = ai.fuel_type === pair[0] ? [ai, this.prefill2] : [this.prefill2, ai];
      this._setDual(true);
      for (const k of AMOUNTS) this._f[k] = a[k] !== null && a[k] !== undefined ? toField(a[k]) : "";
      for (const k of AMOUNTS) this._f2[k] = b[k] !== null && b[k] !== undefined ? toField(b[k]) : "";
      for (const f of [this._f, this._f2]) {
        if (AMOUNTS.every((k) => parseNum(f[k]) !== null)) f.price_per_litre = "";
      }
    }
  }

  get heading() {
    return tr("refuel");
  }

  /** Switch the second fuel on/off; amounts already typed stay with their fuel. */
  _setDual(on) {
    const pair = this._dualFuels();
    if (!on || !pair) {
      const blank = (x) => AMOUNTS.every((k) => parseNum(x[k]) === null);
      if (this._dual && blank(this._f) && !blank(this._f2)) {
        // only the second fuel has amounts: keep that fuel and its amounts
        this._f = { ...this._f, ...Object.fromEntries(AMOUNTS.map((k) => [k, this._f2[k]])), fuel: this._f2.fuel };
        this._order = this._order2;
      }
      this._dual = false;
      return;
    }
    const [a, b] = pair;
    const f = { ...this._f };
    let f2 = { ...this._f2, fuel: b };
    if (f.fuel === b) {
      // amounts typed for the second fuel move to its section
      f2 = { ...f2, ...Object.fromEntries(AMOUNTS.map((k) => [k, f[k]])) };
      for (const k of AMOUNTS) f[k] = "";
      [this._order, this._order2] = [[], this._order];
    }
    this._f = { ...f, fuel: a, fuel_other: "" };
    this._f2 = f2;
    this._dual = true;
  }

  _renderAiNote() {
    if (!this.prefill || this.editing) return nothing;
    return html`<div class="ai-note" role="note">
      <ha-icon icon="mdi:creation"></ha-icon>
      <span>${tr("ai_filled")}${this.note || this._extraNote
        ? html`<span class="sub">${[this.note, this._extraNote].filter(Boolean).join(" ")}</span>`
        : nothing}</span>
    </div>`;
  }

  _renderAiCheck() {
    if (!this._pending) return nothing;
    const ids = Array.isArray(this.entry.photos) ? this.entry.photos : [];
    return html`<section class="ai-check" aria-label=${tr("ai_check_title")}>
      <div class="sec-h"><ha-icon icon="mdi:creation"></ha-icon>${tr("ai_check_title")}</div>
      ${ids.length
        ? html`<div class="thumbs">
            ${ids.map((id, i) => {
              const url = this._photoUrls[id];
              if (url === null) {
                return html`<button class="missing" disabled aria-label=${tr("ai_photo_missing")}>
                  <ha-icon icon="mdi:image-off-outline"></ha-icon>${tr("ai_photo_missing")}
                </button>`;
              }
              return html`<button aria-label=${tr("ai_photo_open", { n: i + 1 })} ?disabled=${!url} @click=${() => (this._zoom = id)}>
                ${url ? html`<img src=${url} alt=${tr("ai_photo_n", { n: i + 1 })} />` : html`<ha-icon icon="mdi:image-outline"></ha-icon>`}
              </button>`;
            })}
          </div>`
        : html`<div class="hint">${tr("ai_no_photos")}</div>`}
      <div class="hint">${tr("ai_check_hint")}</div>
      <button class="btn fill" ?disabled=${this._busy} @click=${() => this.confirm()}>${tr("ai_confirm")}</button>
    </section>`;
  }

  _renderZoom() {
    const url = this._zoom ? this._photoUrls[this._zoom] : null;
    if (!url) return nothing;
    return html`<div class="zoom" role="dialog" aria-label=${tr("ai_check_title")}>
      <div class="zoom-bar">
        <button class="ib" aria-label=${tr("close")} @click=${() => (this._zoom = null)}><ha-icon icon="mdi:close"></ha-icon></button>
      </div>
      <div class="zoom-img" @click=${() => (this._zoom = null)}><img src=${url} alt="" /></div>
    </div>`;
  }

  /** Save the current values as checked: the entry stays AI, its photos go away. */
  async confirm() {
    let entry;
    try {
      entry = this.buildEntry();
    } catch (err) {
      this._error = err.message;
      return;
    }
    await this._call({ type: "vehicle_log/entry/save", entry: { ...entry, ai_pending: false, photos: [] } });
  }

  _set(key, value, sec = 1) {
    const next = { ...(sec === 2 ? this._f2 : this._f), [key]: value };
    if (AMOUNTS.includes(key)) {
      if (sec === 2) this._order2 = [key, ...this._order2.filter((k) => k !== key)];
      else this._order = [key, ...this._order.filter((k) => k !== key)];
      // A complete triple would be saved as-is and could disagree: empty the
      // derived field so it shows as a greyed computed value instead.
      if (AMOUNTS.every((k) => parseNum(next[k]) !== null)) next[refuelDerivedKey(key)] = "";
    }
    if (sec === 2) this._f2 = next;
    else this._f = next;
  }

  /** The amount field to leave empty so the backend derives it, or null. */
  _derivedKey(f = this._f) {
    const filled = AMOUNTS.filter((k) => parseNum(f[k]) !== null);
    if (filled.length === 2) return AMOUNTS.find((k) => !filled.includes(k));
    return null; // untouched complete triple (stored values) is sent unchanged
  }

  _computed(key, f = this._f) {
    const { total, price_per_litre: price, litres } = Object.fromEntries(
      AMOUNTS.map((k) => [k, parseNum(f[k])]),
    );
    if (key === "total" && price !== null && litres !== null) return fmtDec(price * litres, 2, 2);
    if (key === "litres" && total !== null && price) return fmtDec(total / price, 0, 3);
    if (key === "price_per_litre" && total !== null && litres) return fmtDec(total / litres, 2, 3);
    return "";
  }

  /** Amounts to send for one section: the derived one left empty. Throws on bad input. */
  _amountsOf(f) {
    for (const k of AMOUNTS) {
      if (badNum(f[k])) throw new Error(tr("bad_number"));
    }
    const drop = this._derivedKey(f);
    if (AMOUNTS.filter((k) => parseNum(f[k]) !== null).length < 2 && !drop) {
      throw new Error(tr("two_of_three"));
    }
    return Object.fromEntries(AMOUNTS.map((k) => [k, k === drop ? "" : f[k]]));
  }

  /** Price per litre of a section, typed or derived from total / litres; null if unknown. */
  _priceOf(f) {
    const price = parseNum(f.price_per_litre);
    if (price !== null) return price;
    const total = parseNum(f.total);
    const litres = parseNum(f.litres);
    return total !== null && litres ? Math.round((total / litres) * 1000) / 1000 : null;
  }

  /** Both refuels of the dual form; the LPG one takes the petrol section's price. */
  buildEntries() {
    const first = this.buildEntry();
    const f2 = this._f2;
    const second = {
      ...first,
      id: this._newId2,
      ...this._amountsOf(f2),
      fuel_type: f2.fuel,
      petrol_price: "",
      petrol_only: f2.fuel !== LPG && this._hasInstall ? this._f.petrol_only : false,
    };
    first.id = this._newId;
    // both refuels came from the same pump photos
    second.photos = [...first.photos];
    if (first.fuel_type === LPG) {
      first.petrol_only = false;
      const price = this._priceOf(f2);
      first.petrol_price = price === null ? "" : price;
    }
    return [first, second];
  }

  async save() {
    if (!this._dual) return super.save();
    let entries;
    try {
      entries = this.buildEntries();
    } catch (err) {
      this._error = err.message;
      return;
    }
    await this._call({ type: "vehicle_log/entry/save_many", entries });
  }

  buildEntry() {
    const f = this._f;
    const odoErr = intError(f.odometer);
    if (odoErr) throw new Error(odoErr);
    for (const k of ["odometer", "tax_pct", "petrol_price"]) {
      if (badNum(f[k])) throw new Error(tr("bad_number"));
    }
    const amounts = this._amountsOf(f);
    if (!f.date) throw new Error(tr("need_date"));
    const fuel = f.fuel === OTHER ? f.fuel_other.trim() : f.fuel;
    const entry = {
      ...(this.entry || {}),
      kind: "refuel",
      vehicle_id: this.vehicle.id,
      ...amounts,
      fuel_type: fuel || null,
      full_tank: f.full_tank,
      odometer: f.odometer,
      date: f.date,
      time: f.time || null,
      tax_pct: f.tax_pct,
      // no discount fields here: a discount stored on an older refuel is kept via ...this.entry
      comment: f.comment,
      // the store keeps petrol_price only on LPG refuels and petrol_only only on the others
      petrol_price: fuel === LPG ? f.petrol_price : "",
      petrol_only: fuel !== LPG && this._hasInstall ? f.petrol_only : false,
    };
    if (!this.editing) {
      // a new refuel: AI-filled ones wait for a check against the photos
      const ai = Boolean(this.prefill);
      entry.ai = ai;
      entry.ai_pending = ai;
      entry.photos = ai && Array.isArray(this.photos) ? [...this.photos] : [];
    }
    // editing keeps the stored ai / ai_pending / photos (via ...this.entry) unless confirmed
    if (fuel) storage.set(`vehicle_log.fuel.${this.vehicle.id}`, fuel);
    return entry;
  }

  get _hasInstall() {
    const odo = this.vehicle?.lpg?.install_odometer;
    return odo !== null && odo !== undefined;
  }

  get _isLpg() {
    return (this._f.fuel === OTHER ? this._f.fuel_other.trim() : this._f.fuel) === LPG;
  }

  _renderPetrolPrice() {
    const f = this._f;
    // with both fuels the LPG refuel takes the price typed in the petrol section
    if (!this._isLpg || this._dual) return nothing;
    return html`${this.num(tr("petrol_price"), f.petrol_price, (v) => this._set("petrol_price", v), "", "zł/l")}
      <div class="hint">${tr("petrol_price_hint")}</div>`;
  }

  _renderPetrolOnly() {
    const f = this._f;
    const petrol = this._dual ? this._f2.fuel !== LPG : !this._isLpg;
    if (!petrol || !this._hasInstall) return nothing;
    return this.switchRow(tr("petrol_only"), f.petrol_only, (v) => this._set("petrol_only", v), tr("petrol_only_hint"));
  }

  _amount(label, key, suffix, sec = 1) {
    const f = sec === 2 ? this._f2 : this._f;
    const computed = f[key] === "" ? this._computed(key, f) : "";
    return this.num(label, f[key], (v) => this._set(key, v, sec), computed, suffix);
  }

  _renderAmounts(sec = 1) {
    return html`${this._amount(tr("amount"), "total", "zł", sec)}
      <div class="row">
        ${this._amount(tr("price_per_litre"), "price_per_litre", "zł/l", sec)} ${this._amount(tr("litres"), "litres", "l", sec)}
      </div>`;
  }

  _renderFuelAmounts() {
    if (this._dual) {
      const head = (fuel) => html`<div class="sec-h"><ha-icon icon="mdi:gas-station"></ha-icon>${fuelLabel(fuel)}</div>`;
      return html`${head(this._f.fuel)} ${this._renderAmounts(1)} ${head(this._f2.fuel)} ${this._renderAmounts(2)}
        <div class="hint">${tr("two_values_hint")}</div>`;
    }
    return html`${this._renderFuel()} ${this._renderAmounts(1)}
      <div class="hint">${tr("two_values_hint")}</div>`;
  }

  _renderDualSwitch() {
    if (!this._dualFuels()) return nothing;
    return this.switchRow(tr("second_fuel"), this._dual, (v) => this._setDual(v), tr("second_fuel_hint"));
  }

  _segKey(e, types) {
    const d = e.key === "ArrowRight" || e.key === "ArrowDown" ? 1 : e.key === "ArrowLeft" || e.key === "ArrowUp" ? -1 : 0;
    if (!d) return;
    e.preventDefault();
    const i = Math.max(0, types.indexOf(this._f.fuel));
    const next = types[(i + d + types.length) % types.length];
    this._set("fuel", next);
    this.updateComplete.then(() => this.renderRoot.querySelector('.seg button[aria-checked="true"]')?.focus());
  }

  _renderFuel() {
    const f = this._f;
    const types = this._fuelOptions();
    if (this._ownFuels.length) {
      // a single fuel is preselected in _init(); nothing to choose
      if (types.length === 1) return nothing;
      return html`<div class="seg" role="radiogroup" aria-label=${tr("fuel_type")} @keydown=${(e) => this._segKey(e, types)}>
        ${types.map((t, i) => {
          const on = f.fuel === t;
          const tab = on || (!types.includes(f.fuel) && i === 0);
          return html`<button role="radio" tabindex=${tab ? 0 : -1} aria-checked=${on ? "true" : "false"} @click=${() => this._set("fuel", t)}>
            ${on ? html`<ha-icon icon="mdi:check"></ha-icon>` : nothing}${fuelLabel(t)}
          </button>`;
        })}
      </div>`;
    }
    return html`<label
        >${tr("fuel_type")}
        <select @change=${(e) => this._set("fuel", e.target.value)}>
          ${types.map((t) => html`<option value=${t} ?selected=${f.fuel === t}>${fuelLabel(t)}</option>`)}
          <option value=${OTHER} ?selected=${f.fuel === OTHER}>${tr("other_fuel_option")}</option>
        </select>
      </label>
      ${f.fuel === OTHER
        ? this.field(tr("other_fuel"), f.fuel_other, (v) => this._set("fuel_other", v), { maxlength: 30 })
        : nothing}`;
  }

  renderBody() {
    const f = this._f;
    return html`<div class="body">
      ${this._renderAiCheck()} ${this._renderAiNote()} ${this._renderDualSwitch()} ${this._renderFuelAmounts()}
      ${this._renderPetrolPrice()}
      ${this.field(tr("odometer"), f.odometer, (v) => this._set("odometer", v), {
        inputmode: "numeric",
        suffix: "km",
        placeholder: !this.editing && this.vehicle?.odometer != null ? tr("last_value", { value: fmtInt(this.vehicle.odometer) }) : "",
      })}
      ${this.switchRow(tr("full_tank"), f.full_tank, (v) => this._set("full_tank", v), tr("full_tank_hint"))}
      ${this._renderPetrolOnly()}
      <div class="row">
        ${this.field(tr("date"), f.date, (v) => this._set("date", v), { type: "date" })}
        ${this.field(tr("time"), f.time, (v) => this._set("time", v), { type: "time" })}
      </div>
      ${this.expander(
        this._showTax,
        tr("tax"),
        () => (this._showTax = true),
        this.num(tr("tax"), f.tax_pct, (v) => this._set("tax_pct", v), "", "%"),
      )}
      ${this.expander(
        this._showComment,
        tr("comment"),
        () => (this._showComment = true),
        this.textArea(tr("comment"), f.comment, LIMITS.comment, (v) => this._set("comment", v)),
      )}
    </div>
      ${this._renderZoom()}`;
  }
}
customElements.define("vl-refuel-form", VlRefuelForm);
