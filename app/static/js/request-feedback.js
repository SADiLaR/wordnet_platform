// Delegation also covers controls replaced by normal or out-of-band swaps.
function restoreStatus(event) {
  // beforeSwap's elt may be the central error target, not the request source.
  const source = event.detail.requestConfig?.elt || event.detail.elt;
  const control = source?.closest('.status-control');
  control?.querySelectorAll('input[type="radio"]').forEach(function(input) {
    input.checked = input.defaultChecked;
  });
}

let failedRequest = null;

function showRequestError(event, message) {
  failedRequest = event.detail.requestConfig;
  const error = document.getElementById('request-error');
  const wasHidden = error.hidden;
  if (message && error.textContent !== message) error.textContent = message;
  error.hidden = false;
  if (wasHidden) {
    error.scrollIntoView({block: 'nearest'});
  } else {
    // Replay a gentle emphasis without hiding the alert or its contents.
    error.classList.remove('request-error-repeat');
    void error.offsetWidth;
    error.classList.add('request-error-repeat');
  }
}

document.addEventListener('htmx:afterRequest', function(event) {
  // Clear feedback on success for the same method and path, including 204s.
  const request = event.detail.requestConfig;
  if (!event.detail.successful || request.verb !== failedRequest?.verb ||
      request.path !== failedRequest?.path) return;
  failedRequest = null;
  const error = document.getElementById('request-error');
  error.hidden = true;
  error.replaceChildren();
  error.classList.remove('request-error-repeat');
});

document.addEventListener('htmx:beforeSwap', function(event) {
  const detail = event.detail;
  if (detail.xhr.status < 400 || detail.xhr.status >= 600) return;
  restoreStatus(event);
  const response = new DOMParser().parseFromString(detail.serverResponse, 'text/html');
  if (!response.querySelector('#request-error-content')) {
    // Bare responses and proxy/debug pages must never replace editor content.
    detail.shouldSwap = false;
    showRequestError(event, document.getElementById('request-error').dataset.errorMessage);
  }
});

document.addEventListener('htmx:afterSwap', function(event) {
  if (event.detail.target.id === 'request-error') showRequestError(event);
});

document.addEventListener('htmx:sendError', function(event) {
  restoreStatus(event);
  showRequestError(event, document.getElementById('request-error').dataset.networkMessage);
});
