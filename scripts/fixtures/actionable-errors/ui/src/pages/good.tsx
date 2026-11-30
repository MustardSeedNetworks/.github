// Nothing here is reported.
export async function handled() {
  try {
    await save();
  } catch (e) {
    setError(toApiError(e));
  }
  try {
    await save();
  } catch (e) {
    setFailed(true);
    log(e);
  }
  try {
    await save();
  } catch (err) {
    setError(err);
    toast.error('Could not save');
  }
  save().catch((e) => setError(toApiError(e)));
  try {
    await save();
  } catch (e) {
    toast.error(e.message);
    throw e;
  }
  const narrowed = err instanceof Error ? err.message : String(err);
  const label = String(count);
  const text = `${count} items`;
  const words = 'catch {} and String(err) in a string';
  const pattern = /catch {}/g;
  // catch {} in a comment, String(err) too
  const nested = `outer ${`inner ${count}`} ${items.map((i) => `${i}`).join(',')}`;
  return { label, text, words, pattern, nested };
}
