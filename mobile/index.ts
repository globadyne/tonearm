import { registerRootComponent } from 'expo';

import App from './App';
import { registerPlaybackService, syncRemote } from './src/phonePlayer';
import { currentZone, subscribe } from './src/store';

// this phone as a player: the native audio service must be registered at launch
registerPlaybackService();

// lock screen and volume buttons follow the selected zone (when it isn't this phone)
let lastKey = '';
subscribe(() => {
  const z = currentZone();
  const key = z ? [z.id, z.online, z.state, z.now_playing?.id].join('|') : '';
  if (key !== lastKey) {
    lastKey = key;
    syncRemote(z);
  }
});

// registerRootComponent calls AppRegistry.registerComponent('main', () => App);
// It also ensures that whether you load the app in Expo Go or in a native build,
// the environment is set up appropriately
registerRootComponent(App);
