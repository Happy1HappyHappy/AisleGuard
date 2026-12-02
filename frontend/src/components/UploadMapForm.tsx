import { useState } from 'react';
import type { FormEvent } from 'react';
import * as api from '../lib/api';

export function UploadMapForm({ onUploaded }: { onUploaded(m: api.MapMeta): void }) {
  const [name, setName] = useState('');
  const [yaml, setYaml] = useState<File | null>(null);
  const [image, setImage] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!yaml || !image) {
      setError('請選擇 .yaml 和地圖圖片（.pgm 或 .png）');
      return;
    }
    const finalName = name.trim() || yaml.name.replace(/\.ya?ml$/i, '');
    setBusy(true);
    setError(null);
    try {
      const m = await api.uploadMap(finalName, yaml, image);
      setName('');
      setYaml(null);
      setImage(null);
      setFormKey((k) => k + 1);
      onUploaded(m);
    } catch (err) {
      setError(api.errorMessage(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="stack" onSubmit={submit} key={formKey}>
      <label className="field">
        <span>名稱</span>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：4 樓走廊" />
      </label>
      <label className="field">
        <span>地圖 yaml</span>
        <input type="file" accept=".yaml,.yml" onChange={(e) => setYaml(e.target.files?.[0] ?? null)} />
      </label>
      <label className="field">
        <span>地圖圖片</span>
        <input type="file" accept=".pgm,.png" onChange={(e) => setImage(e.target.files?.[0] ?? null)} />
      </label>
      {error && <p className="error-text">{error}</p>}
      <button type="submit" className="primary" disabled={busy}>
        {busy ? '上傳中…' : '上傳地圖'}
      </button>
      <p className="muted small">用 SLAM Toolbox 存下來的 map.yaml 和 map.pgm。</p>
    </form>
  );
}
