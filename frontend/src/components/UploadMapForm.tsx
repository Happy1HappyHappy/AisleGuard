import { useState } from 'react';
import type { FormEvent } from 'react';
import * as api from '../lib/api';

export function UploadMapForm({ onUploaded, onCancel }: { onUploaded(m: api.MapMeta): void; onCancel?(): void }) {
  const [name, setName] = useState('');
  const [yaml, setYaml] = useState<File | null>(null);
  const [image, setImage] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [formKey, setFormKey] = useState(0);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!yaml || !image) {
      setError('Choose the map .yaml file and its image (.pgm or .png).');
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
        <span>Name</span>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="For example: Building B, ground floor" />
      </label>
      <div className="field-row">
        <label className="field">
          <span>Map file (.yaml)</span>
          <input type="file" accept=".yaml,.yml" onChange={(e) => setYaml(e.target.files?.[0] ?? null)} />
        </label>
        <label className="field">
          <span>Map image (.pgm or .png)</span>
          <input type="file" accept=".pgm,.png" onChange={(e) => setImage(e.target.files?.[0] ?? null)} />
        </label>
      </div>
      <p className="muted small">Use the map.yaml and map.pgm that SLAM Toolbox saved.</p>
      {error && <p className="error-text">{error}</p>}
      <div className="row">
        <button type="submit" className="primary" disabled={busy}>
          {busy ? 'Uploading…' : 'Upload map'}
        </button>
        {onCancel && (
          <button type="button" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
