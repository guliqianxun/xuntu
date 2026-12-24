// What Settings says about a saved key, and which address it saves one for (#95). The server
// decides whether a key is sent; these lines must agree with it (tests/test_key_address_binding.py).
import assert from 'node:assert/strict';
import {
  canListModels,
  describeProfileCredential,
  isProfileComplete,
  keysToSave,
} from '../src/app/model-keys.ts';

const model = (id, provider, base_url, supports_vision = true) => ({
  id,
  name: id,
  provider,
  base_url,
  supports_vision,
});
const HOME = 'https://models.example.com';
const saved = {
  credential_masks: { vlm_api_key: '••••1234' },
  credential_origins: { vlm_api_key: [HOME] },
  profile_credential_masks: { own: '••••5678', kept: '••••9999' },
  profile_credential_origins: { own: [HOME], kept: [] },
  default_origins: { google: 'https://generativelanguage.googleapis.com' },
};
const about = (...args) => describeProfileCredential(model(...args), saved);

// At the address it was saved for, however that is written.
for (const url of [`${HOME}/v1`, 'HTTPS://Models.Example.com:443/v1/', ` ${HOME} `]) {
  const own = about('own', 'openai_compatible', url);
  assert.deepEqual([own.ready, own.moved, own.shared], [true, false, false], url);
  assert.ok(own.summary.includes(HOME) && own.label.includes(HOME), 'the address is shown');
  const shared = about('other', 'openai_compatible', url);
  assert.deepEqual([shared.ready, shared.moved, shared.shared], [true, false, true], url);
}

// Anywhere else the key has to be entered again: another host, port or scheme.
for (const url of [
  'https://elsewhere.example.com/v1',
  `${HOME}:8443/v1`,
  'http://models.example.com/v1',
]) {
  for (const id of ['own', 'other']) {
    const info = about(id, 'openai_compatible', url);
    assert.deepEqual([info.ready, info.moved], [false, true], `${id} ${url}`);
    assert.ok(info.summary.includes('重新填写') && info.summary.includes(HOME));
  }
}
assert.equal(about('kept', 'openai_compatible', HOME).moved, true, 'a key for no address');
assert.equal(about('own', 'openai_compatible', 'https:/').moved, false, 'still being typed');

// A blank address is the provider's own.
assert.equal(about('other', 'google', '').moved, true);
// The cloud gateway never uses the other shared keys, so there is none to enter "again".
assert.equal(about('other', 'xuntu_cloud', HOME).moved, false);

// The gateway has no default address (#107): without one nothing is sent, whatever keys there are,
// and no role is given it unasked. An address in the server's environment is one.
const keyed = { credential_masks: { xuntu_cloud_api_key: '••••1234' } };
const blank = model('g', 'xuntu_cloud', ' ');
const nowhere = describeProfileCredential(blank, keyed);
assert.deepEqual([nowhere.ready, nowhere.noAddress], [false, true]);
assert.match(nowhere.summary, /没有填写服务地址，不会发送请求/);
assert.equal(isProfileComplete(blank, keyed), false);
assert.equal(isProfileComplete(model('g', 'xuntu_cloud', HOME), keyed), true);
const served = { ...keyed, default_origins: { xuntu_cloud: HOME } };
assert.equal(describeProfileCredential(blank, served).noAddress, undefined);
assert.equal(isProfileComplete(blank, served), true);
// Asking for its models needs an address too.
assert.deepEqual([canListModels(blank, keyed), canListModels(blank, served)], [false, true]);
assert.equal(canListModels(model('x', 'openai_compatible', ' '), keyed), false);
assert.equal(canListModels(model('x', 'google', ''), keyed), true);

// A second shared key that is for this address is used before one that is not.
const two = {
  credential_masks: { vlm_api_key: '••••1234', model_api_key: '••••4321' },
  credential_origins: { vlm_api_key: [HOME], model_api_key: ['http://127.0.0.1:11434'] },
};
const local = describeProfileCredential(
  model('x', 'openai_compatible', 'http://127.0.0.1:11434/v1'),
  two,
);
assert.ok(local.ready && local.summary.includes('••••4321'));

// The environment's key comes before a shared one, and after the configuration's own.
const server = (environment_origins) => ({ ...saved, environment_origins });
const env = (origins, id = 'other', url = `${HOME}/v1`, vision = true) =>
  describeProfileCredential(
    model(id, 'openai_compatible', url, vision),
    server({ openai_compatible: { vlm: origins } }),
  );
assert.ok(env([HOME]).ready && env([HOME]).summary.includes('环境变量'));
assert.ok(env(['https://elsewhere.example.com']).moved, 'a shared key does not stand in for it');
const unbound = env([]);
assert.deepEqual([unbound.ready, unbound.moved], [false, true], 'no address: not sent');
assert.ok(unbound.summary.includes('没有写明服务地址'));
assert.ok(env([], 'own').ready, 'its own key is used instead');
assert.ok(env([], 'other', HOME, false).ready, 'the vision key is not the text one');
// One for Google says nothing about an OpenAI-compatible service.
const google = describeProfileCredential(model('x', 'openai_compatible', HOME), {
  environment_origins: { google: { vlm: [HOME], model: [HOME] } },
});
assert.deepEqual([google.shared, google.label], [false, '未配密钥']);

// Every key is saved with the address on screen.
const typed = { a: ' sk-a ', b: 'sk-b', c: 'sk-c', d: '   ' };
const request = keysToSave(
  [
    model('a', 'openai_compatible', `${HOME}/v1/`),
    model('b', 'google', ''),
    model('c', 'google', 'https://proxy.example.com'),
    model('d', 'deepseek', ''),
  ],
  typed,
  {},
);
assert.deepEqual(request, {
  google_api_key: 'sk-b',
  key_services: { google_api_key: { provider: 'google', base_url: '' } },
  profile_keys: { a: 'sk-a', c: 'sk-c' },
  profile_key_services: {
    a: { provider: 'openai_compatible', base_url: `${HOME}/v1` },
    c: { provider: 'google', base_url: 'https://proxy.example.com' },
  },
});
assert.equal(keysToSave([model('d', 'deepseek', '')], typed, {}), null, 'nothing typed');

// The first cloud key is also the parsing service's.
const cloud = keysToSave([model('a', 'xuntu_cloud', '')], typed, {});
assert.equal(cloud.xuntu_cloud_api_key, 'sk-a');
assert.equal(cloud.profile_keys.a, 'sk-a');
