import { useId, useState } from 'react';
import { Button } from 'primereact/button';
import { Dialog } from 'primereact/dialog';
import { InputText } from 'primereact/inputtext';
import { api, type PreviewShare, type PreviewShareKind } from '../api/client';
import { useUser } from '../context/UserContext';

interface Props {
  kind: PreviewShareKind;
  targetId: string;
  canCreate?: boolean;
}

export function PreviewSharesButton({ kind, targetId, canCreate = true }: Props) {
  const { currentUser } = useUser();
  const id = useId();
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [shares, setShares] = useState<PreviewShare[] | null>(null);
  const [customer, setCustomer] = useState('');
  const [expiry, setExpiry] = useState('');
  const [issued, setIssued] = useState<{ id: string; url: string } | null>(null);

  if (currentUser.role !== 'PRODUCT_OWNER' && currentUser.role !== 'ADMIN') return null;

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Die Freigabelinks konnten nicht geladen oder geändert werden.');
    } finally {
      setBusy(false);
    }
  }

  function open() {
    setVisible(true);
    setShares(null);
    void run(async () => setShares(await api.listPreviewShares(kind, targetId)));
  }

  return (
    <>
      <Button type="button" size="small" text icon="pi pi-link" label="Freigabelinks" onClick={open} />
      <Dialog
        header="Freigabelinks" visible={visible} modal closable={!busy} closeOnEscape={!busy}
        style={{ width: '32rem', maxWidth: '95vw' }}
        onHide={() => {
          setVisible(false);
          setIssued(null);
          setCustomer('');
          setExpiry('');
        }}
      >
        <div className="flex flex-column gap-3">
          {error && <p role="alert" className="m-0 text-red-600">{error}</p>}
          {canCreate && shares && (
            <form className="flex flex-column gap-2" onSubmit={(event) => {
              event.preventDefault();
              void run(async () => {
                const { url, ...share } = await api.createPreviewShare(kind, targetId, {
                  customer_label: customer.trim(), expires_at: new Date(expiry).toISOString(),
                });
                setShares((previous) => [share, ...(previous ?? [])]);
                setIssued({ id: share.id, url });
                setCustomer('');
                setExpiry('');
              });
            }}>
              <label htmlFor={`${id}-customer`}>Kundenbezeichnung</label>
              <InputText id={`${id}-customer`} required maxLength={150} value={customer}
                onChange={(event) => setCustomer(event.target.value)} />
              <label htmlFor={`${id}-expiry`}>Gültig bis</label>
              <InputText id={`${id}-expiry`} type="datetime-local" required value={expiry}
                onChange={(event) => setExpiry(event.target.value)} />
              <Button type="submit" size="small" label="Link erstellen" disabled={busy || !customer.trim() || !expiry} />
            </form>
          )}
          {issued && (
            <div className="flex flex-column gap-1">
              <label htmlFor={`${id}-link`}>Freigabelink jetzt kopieren</label>
              <InputText id={`${id}-link`} readOnly value={issued.url} onFocus={(event) => event.target.select()} />
            </div>
          )}
          {!shares && busy && <span role="status">Freigabelinks werden geladen.</span>}
          {shares?.length === 0 && <span>Keine Freigabelinks vorhanden.</span>}
          {shares && shares.length > 0 && (
            <ul className="list-none p-0 m-0 flex flex-column gap-2">
              {shares.map((share) => (
                <li key={share.id} className="flex align-items-center justify-content-between gap-2">
                  <div>
                    <strong>{share.customer_label}</strong>
                    <div className="text-sm">{new Date(share.expires_at).toLocaleString('de-AT')}</div>
                  </div>
                  {share.revoked_at ? <span>Widerrufen</span>
                    : Date.parse(share.expires_at) <= Date.now() ? <span>Abgelaufen</span>
                    : <Button type="button" size="small" text label="Widerrufen"
                        aria-label={`Freigabe für ${share.customer_label} widerrufen`} disabled={busy}
                        onClick={() => void run(async () => {
                          const { revoked_at } = await api.revokePreviewShare(share.id);
                          if (issued?.id === share.id) setIssued(null);
                          setShares((previous) => previous?.map((row) => row.id === share.id ? { ...row, revoked_at } : row) ?? null);
                        })} />}
                </li>
              ))}
            </ul>
          )}
        </div>
      </Dialog>
    </>
  );
}
