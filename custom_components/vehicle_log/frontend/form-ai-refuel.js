import { VlForm, html, css, nothing, errorText } from "./ui.js";
import { t } from "./i18n.js";

const MAX_PHOTOS = 5;
const MAX_EDGE = 1280;
const QUALITY = 0.7;
const MAX_BYTES = 1_000_000; // per photo, after downscaling; the backend checks it too

/** Downscale a photo to MAX_EDGE on the long side and re-encode it as JPEG. */
async function shrink(file) {
  const bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  const scale = Math.min(1, MAX_EDGE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close?.();
  let blob = null;
  for (const q of [QUALITY, 0.5, 0.35]) {
    blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", q));
    if (blob && blob.size <= MAX_BYTES) break;
  }
  if (!blob) throw new Error(t("ai_photo_error"));
  return blob;
}

/**
 * When the photo was taken, from its JPEG EXIF (DateTimeOriginal, else DateTime),
 * as a local "YYYY-MM-DDTHH:MM:SS" string, or null. Read from the original file:
 * the downscaled copy has no EXIF.
 */
async function exifTakenAt(file) {
  try {
    const view = new DataView(await file.slice(0, 131072).arrayBuffer());
    if (view.byteLength < 4 || view.getUint16(0) !== 0xffd8) return null;
    let off = 2;
    while (off + 4 <= view.byteLength) {
      const marker = view.getUint16(off);
      const size = view.getUint16(off + 2);
      if ((marker & 0xff00) !== 0xff00 || marker === 0xffda) return null;
      // APP1 with "Exif\0\0"
      if (marker === 0xffe1 && off + 10 <= view.byteLength && view.getUint32(off + 4) === 0x45786966) {
        return readExifDate(view, off + 10, Math.min(view.byteLength, off + 2 + size));
      }
      off += 2 + size;
    }
  } catch (_err) {
    // no or broken EXIF: fall back to the file time
  }
  return null;
}

function readExifDate(view, tiff, end) {
  const little = view.getUint16(tiff) === 0x4949;
  const u16 = (o) => view.getUint16(o, little);
  const u32 = (o) => view.getUint32(o, little);
  const ascii = (o, n) => {
    let s = "";
    for (let i = 0; i < n && o + i < end; i++) {
      const c = view.getUint8(o + i);
      if (!c) break;
      s += String.fromCharCode(c);
    }
    return s;
  };
  const tags = (ifd) => {
    const out = {};
    if (ifd + 2 > end) return out;
    const n = u16(ifd);
    for (let i = 0; i < n; i++) {
      const e = ifd + 2 + i * 12;
      if (e + 12 > end) break;
      const tag = u16(e);
      if (tag === 0x8769) out.exif = tiff + u32(e + 8);
      else if ((tag === 0x9003 || tag === 0x0132) && u16(e + 2) === 2) out[tag] = ascii(tiff + u32(e + 8), u32(e + 4));
    }
    return out;
  };
  const ifd0 = tags(tiff + u32(tiff + 4));
  const sub = ifd0.exif ? tags(ifd0.exif) : {};
  const raw = sub[0x9003] || ifd0[0x9003] || ifd0[0x0132] || "";
  const m = /^(\d{4}):(\d{2}):(\d{2}) (\d{2}):(\d{2}):(\d{2})/.exec(raw);
  return m ? `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}` : null;
}

function toBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}

/** Sheet: attach pump photos, let Claude read them, hand the suggestion to the refuel form. */
export class VlAiRefuelForm extends VlForm {
  static properties = {
    ...VlForm.properties,
    _photos: { state: true },
  };
  static styles = [
    VlForm.styles,
    css`
      .photos { display: grid; grid-template-columns: repeat(auto-fill, minmax(96px, 1fr)); gap: 8px; }
      .thumb { position: relative; aspect-ratio: 1; border-radius: 12px; overflow: hidden; background: var(--secondary-background-color, #e5e5e5); }
      .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; }
      .thumb button {
        position: absolute; top: 4px; right: 4px; width: 32px; height: 32px; min-height: 32px; padding: 0; border: 0;
        border-radius: 50%; display: flex; align-items: center; justify-content: center;
        background: rgba(0, 0, 0, 0.6); color: #fff; --mdc-icon-size: 18px;
      }
      .add {
        aspect-ratio: 1; border-radius: 12px; border: 2px dashed var(--divider-color, rgba(127, 127, 127, 0.5));
        display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 4px; padding: 4px;
        font-size: 13px; text-align: center; cursor: pointer; color: var(--primary-color, #03a9f4); --mdc-icon-size: 28px;
      }
      .add input { display: none; }
      .busy { display: flex; align-items: center; gap: 12px; font-size: 14px; }
      .spin {
        width: 20px; height: 20px; border-radius: 50%; flex: none;
        border: 3px solid color-mix(in srgb, var(--primary-color, #03a9f4) 25%, transparent);
        border-top-color: var(--primary-color, #03a9f4); animation: spin 0.9s linear infinite;
      }
      @keyframes spin { to { transform: rotate(360deg); } }
    `,
  ];

  constructor() {
    super();
    this._photos = []; // {file, url}
    this._run = 0;
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._run += 1; // a late answer after closing is ignored
    for (const p of this._photos) URL.revokeObjectURL(p.url);
  }

  get heading() {
    return t("ai_refuel");
  }

  _add(e) {
    const files = [...(e.target.files || [])].filter((f) => f.type.startsWith("image/") || !f.type);
    e.target.value = "";
    const room = MAX_PHOTOS - this._photos.length;
    if (files.length > room) this._error = t("ai_max_photos", { n: MAX_PHOTOS });
    else this._error = "";
    this._photos = [...this._photos, ...files.slice(0, Math.max(0, room)).map((file) => ({ file, url: URL.createObjectURL(file) }))];
  }

  _remove(i) {
    URL.revokeObjectURL(this._photos[i].url);
    this._photos = this._photos.filter((_, j) => j !== i);
    this._error = "";
  }

  async save() {
    if (!this._photos.length) {
      this._error = t("ai_need_photo");
      return;
    }
    const run = ++this._run;
    this._busy = true;
    this._error = "";
    try {
      const images = [];
      for (const { file } of this._photos) {
        const blob = await shrink(file);
        images.push({
          data: await toBase64(blob),
          // the photo's own time (EXIF) first, the file time otherwise
          taken_at: (await exifTakenAt(file)) || (file.lastModified ? new Date(file.lastModified).toISOString() : null),
        });
      }
      const result = await this.hass.callWS({ type: "vehicle_log/recognize_refuel", vehicle_id: this.vehicle.id, images });
      if (run !== this._run) return;
      this.dispatchEvent(new CustomEvent("recognized", { detail: result, bubbles: true, composed: true }));
    } catch (err) {
      if (run !== this._run) return;
      const key = err?.code && `err_${err.code}`;
      if (key && t(key) !== key) {
        // ai_failed carries a short, token-free reason from the backend
        const reason = err.code === "ai_failed" && err.message && err.message !== err.code ? ` (${err.message})` : "";
        this._error = t(key) + reason;
      } else this._error = errorText(err);
    } finally {
      if (run === this._run) this._busy = false;
    }
  }

  _manual() {
    this._run += 1;
    this.dispatchEvent(new CustomEvent("manual", { bubbles: true, composed: true }));
  }

  renderBody() {
    const full = this._photos.length >= MAX_PHOTOS;
    return html`<div class="body">
      <div class="hint">${t("ai_photos_hint")}</div>
      <div class="photos">
        ${this._photos.map(
          (p, i) => html`<div class="thumb">
            <img src=${p.url} alt=${t("ai_photo_n", { n: i + 1 })} />
            <button aria-label=${t("ai_remove_photo")} ?disabled=${this._busy} @click=${() => this._remove(i)}>
              <ha-icon icon="mdi:close"></ha-icon>
            </button>
          </div>`,
        )}
        ${full || this._busy
          ? nothing
          : html`<label class="add">
              <ha-icon icon="mdi:camera-plus"></ha-icon>${t("ai_add_photo")}
              <input type="file" accept="image/*" multiple @change=${(e) => this._add(e)} />
            </label>`}
      </div>
      ${this._busy ? html`<div class="busy" role="status"><span class="spin"></span>${t("ai_recognizing")}</div>` : nothing}
    </div>`;
  }

  _renderFooter() {
    return html`<footer>
      ${this._error ? html`<div class="error" role="alert">${this._error}</div>` : nothing}
      <div class="foot-row">
        <button class="btn fill" ?disabled=${this._busy || !this._photos.length} @click=${() => this.save()}>
          ${t("ai_recognize")}
        </button>
        <span class="spacer"></span>
        <button class="btn text" @click=${() => this._manual()}>${t("ai_manual")}</button>
      </div>
    </footer>`;
  }
}
customElements.define("vl-ai-refuel-form", VlAiRefuelForm);
