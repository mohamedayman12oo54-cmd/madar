/** What public/checkout.html needs to hold Kashier's page: its address and the three lines shown beside it.
 *  Kept in sessionStorage on purpose: only our own pages can write it, so no link can make our checkout page
 *  show someone else's payment form. No sign-in token and nothing about the person goes in it. */
export function handToCheckoutPage(url, summary) {
  window.sessionStorage.setItem("madar.checkout", JSON.stringify({ url, ...summary }));
}
