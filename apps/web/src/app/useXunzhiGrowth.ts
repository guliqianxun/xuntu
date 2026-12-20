import { useCallback, useEffect, useState } from 'react';
import { api } from './api';
import {
  cartNotice,
  markCartSeen,
  seenCart,
  type CartSize,
  type Footprints,
} from './xunzhi-growth';

export const loadFootprints = () =>
  api<Footprints>(`/analytics/footprints?tz_offset=${new Date().getTimezoneOffset()}`);

/** The library home's one notice about 寻之's cart: when first met, and when the cart grows. */
export function useXunzhiGrowth(atHome: boolean, shown: boolean) {
  const [cart, setCart] = useState<CartSize | null>(null);
  const [seen, setSeen] = useState(() => seenCart(localStorage));

  useEffect(() => {
    if (!atHome || !shown) return;
    let active = true;
    loadFootprints()
      .then((value) => active && setCart(value.cart.size))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, [atHome, shown]);

  const acknowledge = useCallback(() => {
    if (cart === null) return;
    markCartSeen(localStorage, cart);
    setSeen(cart);
  }, [cart]);

  return { notice: shown && cart !== null ? cartNotice(seen, cart) : null, acknowledge };
}
