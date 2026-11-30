// Every violation carries `// expect: <rule>` on the line the checker reports.
export async function empty() {
  try {
    await save();
  } catch {} // expect: empty-catch
  try {
    await save();
  } catch (e) { // expect: empty-catch
    // ignore
  }
  save().catch(() => {}); // expect: empty-catch
  save().catch((_) => undefined); // expect: empty-catch
}

export async function opaque() {
  try {
    await save();
  } catch (e) { // expect: opaque-catch
    setFailed(true);
  }
  try {
    await save();
  } catch { // expect: opaque-catch
    setError('Failed to save');
    return;
  }
  save().catch((err) => { // expect: opaque-catch
    setStatus(`failed`);
  });
}

export async function stringified() {
  try {
    await save();
  } catch (err) {
    setMessage(String(err)); // expect: string-err
    setDetail(`Could not save: ${err}`); // expect: string-err
    log(String(error)); // expect: string-err
  }
}

export async function toastOnly() {
  try {
    await save();
  } catch (e) { // expect: toast-only
    toast.error('Could not save');
  }
  try {
    await save();
  } catch (e) { // expect: toast-only
    showToast(`Failed: ${e.message}`);
    notify('again');
  }
  save().catch(() => { // expect: toast-only
    addToast({ kind: 'error', text: 'no' });
  });
}

// TanStack Query error callbacks: trellis's survey lifecycle (audit 2026-11-30).
const transitionFailed = (error: unknown) => // expect: toast-only
  addToast(t('surveys.transitionFailed'), 'error');

export const mutations = {
  start: { mutationFn: start, onError: transitionFailed },
  remove: {
    mutationFn: remove,
    onError: (error) => { // expect: toast-only
      setConfirmingDelete(false);
      addToast(t('surveys.deleteFailed'), 'error');
    },
  },
  report: {
    mutationFn: report,
    onError: (error) => // expect: toast-only
      addToast(t('surveys.reportFailed'), 'error'),
  },
};

export function fireAndForget() {
  save().catch((e) => toast.error('Could not save')); // expect: toast-only
}
