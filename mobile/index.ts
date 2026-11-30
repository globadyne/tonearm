import { registerRootComponent } from 'expo';

import App from './App';
import { registerPlaybackService } from './src/phonePlayer';

// this phone as a player: the native audio service must be registered at launch
registerPlaybackService();

// registerRootComponent calls AppRegistry.registerComponent('main', () => App);
// It also ensures that whether you load the app in Expo Go or in a native build,
// the environment is set up appropriately
registerRootComponent(App);
