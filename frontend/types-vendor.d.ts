declare module "@novnc/novnc" {
  export default class RFB {
    constructor(target: HTMLElement, urlOrChannel: string, options?: { credentials?: { username?: string; password?: string; target?: string } });
    scaleViewport: boolean;
    resizeSession: boolean;
    clipViewport: boolean;
    viewOnly: boolean;
    addEventListener(type: string, listener: (e: Event) => void): void;
    disconnect(): void;
    sendCredentials(credentials: { username?: string; password?: string; target?: string }): void;
    sendCtrlAltDel(): void;
  }
}

declare module "guacamole-common-js" {
  /* eslint-disable @typescript-eslint/no-explicit-any */
  const Guacamole: any;
  export default Guacamole;
}
