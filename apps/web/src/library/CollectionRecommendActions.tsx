import { useState } from 'react';
import { api } from '../app/api';
import { RECOMMEND_INTERVAL_MINUTES, buildRecommendUrl } from './recommend';
import { emitRssChanged, type RssFeed } from './rss-types';

/**
 * From a collection to what it leads to, where the collection is. Asking takes some ten seconds and
 * leaves the reader where they are; the way to the answer appears here when there is one.
 */
export function CollectionRecommendActions({
  collectionId,
  feed,
  onOpen,
}: {
  collectionId: string;
  /** The collection's recommendation source, once it has one. */
  feed: RssFeed | undefined;
  onOpen: (feed: RssFeed, map: boolean) => void;
}) {
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState('');

  async function ask() {
    setAsking(true);
    setError('');
    try {
      await api('/rss/feeds', {
        method: 'POST',
        body: JSON.stringify({
          feed_url: feed?.feed_url ?? buildRecommendUrl(collectionId, ''),
          refresh_interval_minutes: feed?.refresh_interval_minutes ?? RECOMMEND_INTERVAL_MINUTES,
          fetch_now: true,
        }),
      });
    } catch (failure) {
      setError((failure as Error).message);
    } finally {
      setAsking(false);
      // The source may have been made even when its first answer failed.
      emitRssChanged();
    }
  }

  if (feed && feed.total_count > 0) {
    return (
      <>
        <button type="button" className="button small" onClick={() => onOpen(feed, false)}>
          推荐{feed.unread_count > 0 && ` ${feed.unread_count}`}
        </button>
        <button type="button" className="button small" onClick={() => onOpen(feed, true)}>
          脉络
        </button>
      </>
    );
  }
  return (
    <>
      <button
        type="button"
        className="button small"
        disabled={asking}
        title="拿这个分类里的文献去 OpenAlex 找下一篇该读的"
        onClick={() => void ask()}
      >
        {asking ? '正在找文献…' : '找文献'}
      </button>
      {error && (
        <span className="collection-actions-error" role="alert">
          {error}
        </span>
      )}
    </>
  );
}
