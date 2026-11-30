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

// An error callback that keeps the failure next to the action is fine, even
// when it also raises a toast.
const startFailed = (error: unknown) => setActionError(toApiError(error));

export const goodMutations = {
  start: { mutationFn: start, onError: startFailed },
  remove: {
    mutationFn: remove,
    onError: (error: unknown) => {
      setActionError(toApiError(error));
      addToast(t('surveys.deleteFailed'), 'error');
    },
  },
};
