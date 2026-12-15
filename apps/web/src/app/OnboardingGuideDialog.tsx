import { useEffect, useState } from 'react';
import { ModalDialog } from '../ui';
import { XuntuBrandMark } from './BrandMarks';
import { ONBOARDING_SHORTCUTS, ONBOARDING_STEPS, type OnboardingAction } from './onboarding';
import { track } from './usage';
import './onboarding.css';

export function OnboardingGuideDialog({
  onClose,
  onAction,
}: {
  onClose: () => void;
  onAction?: (action: OnboardingAction) => void;
}) {
  const [stepIndex, setStepIndex] = useState(0);
  const step = ONBOARDING_STEPS[stepIndex] ?? ONBOARDING_STEPS[0];
  const isFirst = stepIndex === 0;
  const isLast = stepIndex === ONBOARDING_STEPS.length - 1;

  useEffect(() => {
    track('onboarding.open');
  }, []);

  function finish() {
    track('onboarding.complete');
    onClose();
  }

  function triggerAction(action: OnboardingAction) {
    track('onboarding.complete');
    onClose();
    onAction?.(action);
  }

  return (
    <ModalDialog
      title="新手引导"
      size="lg"
      unwrappedBody
      className="onboarding-dialog"
      onClose={onClose}
      onKeyDown={(event) => {
        event.stopPropagation();
        if (event.key === 'ArrowRight' && !isLast) {
          event.preventDefault();
          setStepIndex((idx) => Math.min(ONBOARDING_STEPS.length - 1, idx + 1));
        } else if (event.key === 'ArrowLeft' && !isFirst) {
          event.preventDefault();
          setStepIndex((idx) => Math.max(0, idx - 1));
        }
      }}
    >
      <div className="onboarding-shell">
        <div className="onboarding-hero">
          <span className="onboarding-logo" aria-hidden="true">
            <XuntuBrandMark size={34} />
          </span>
          <div className="onboarding-hero-copy">
            <strong>欢迎使用寻途 Xuntu</strong>
            <p>60 秒了解核心工作流：从聚合筛选到原文精读，再到带溯源带走。</p>
          </div>
        </div>

        <nav className="onboarding-stepper" aria-label="新手引导步骤">
          {ONBOARDING_STEPS.map((item, idx) => {
            const active = idx === stepIndex;
            const visited = idx < stepIndex;
            return (
              <button
                key={item.id}
                type="button"
                className={`onboarding-step-pill${active ? ' is-active' : ''}${
                  visited ? ' is-visited' : ''
                }`}
                aria-current={active ? 'step' : undefined}
                onClick={() => setStepIndex(idx)}
              >
                <span className="onboarding-step-num" aria-hidden="true">
                  {idx + 1}
                </span>
                <span>{item.shortLabel}</span>
              </button>
            );
          })}
        </nav>

        <div className="onboarding-body">
          <div className="onboarding-stage">
            <span className="onboarding-eyebrow">{step.eyebrow}</span>
            <h3 className="onboarding-title">{step.title}</h3>
            <p className="onboarding-summary">{step.summary}</p>

            <ul className="onboarding-points">
              {step.points.map((point) => (
                <li key={point.lead}>
                  <strong>{point.lead}</strong>
                  <span>{point.detail}</span>
                </li>
              ))}
            </ul>

            {step.note && <p className="onboarding-note">{step.note}</p>}

            {step.actions.length > 0 && onAction && (
              <div className="onboarding-quick-actions">
                {step.actions.map((action) => (
                  <button
                    key={action.id}
                    type="button"
                    className="button small onboarding-action-btn"
                    onClick={() => triggerAction(action.id)}
                  >
                    {action.label} →
                  </button>
                ))}
              </div>
            )}
          </div>

          <details className="app-details onboarding-shortcuts">
            <summary>常用快捷键速查（随时可点右上角「?」重看本教程）</summary>
            <dl className="onboarding-shortcut-list">
              {ONBOARDING_SHORTCUTS.map((item) => (
                <div key={item.keys}>
                  <dt>
                    <kbd>{item.keys}</kbd>
                  </dt>
                  <dd>{item.desc}</dd>
                </div>
              ))}
            </dl>
          </details>
        </div>

        <footer className="app-dialog-footer onboarding-footer">
          <div>
            <button type="button" className="text-button" onClick={onClose}>
              跳过引导
            </button>
          </div>
          {!isFirst && (
            <button
              type="button"
              className="button"
              onClick={() => setStepIndex((idx) => Math.max(0, idx - 1))}
            >
              上一步
            </button>
          )}
          {isLast ? (
            <button type="button" className="button primary" onClick={finish}>
              开始使用
            </button>
          ) : (
            <button
              type="button"
              className="button primary"
              onClick={() => setStepIndex((idx) => Math.min(ONBOARDING_STEPS.length - 1, idx + 1))}
            >
              下一步 ({stepIndex + 1}/{ONBOARDING_STEPS.length})
            </button>
          )}
        </footer>
      </div>
    </ModalDialog>
  );
}
