/** Zählt, wie oft ein Knopf zwischen gesperrt und frei wechselt, auch wenn der Wechsel nur einen Augenblick dauert. */
export function disabledChanges(button: HTMLElement): () => number {
  let changes = 0;
  const observer = new MutationObserver((records) => { changes += records.length; });
  observer.observe(button, { attributes: true, attributeFilter: ['disabled'] });
  return () => {
    changes += observer.takeRecords().length;
    return changes;
  };
}
