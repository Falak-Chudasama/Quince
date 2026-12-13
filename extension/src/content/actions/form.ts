import { BridgeError } from '../../shared/errors.js';
import { executeType } from './type.js';

export async function executeFillForm(refs: string[], values: string[]): Promise<void> {
  if (!Array.isArray(refs) || !Array.isArray(values)) {
    throw new BridgeError('invalid_argument', 'refs and values must both be arrays');
  }
  if (refs.length !== values.length) {
    throw new BridgeError('invalid_argument', 'refs and values arrays must have identical length');
  }

  for (let i = 0; i < refs.length; i++) {
    const ref = refs[i]!;
    const val = values[i]!;
    await executeType(ref, val, true, false);
  }
}
