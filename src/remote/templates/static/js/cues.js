'use strict';

/*
 * What a cue sends, and the layer it belongs to. No page here, only data.
 *
 * A layer is one thing the show controls: { name, protocol, muted, ...connection }.
 * The connection is where its messages go. A cue belongs to a layer by name (`lane`)
 * and carries the connection and the command, so the player can send it without
 * looking anything up. Keep the two alike: connect() after every change.
 */
const Cues = (() => {
    const PROTOCOLS = {
        osc: {
            name: 'OSC',
            connection: { host: '127.0.0.1', port: 9000 },
            help: 'Messages over the network, to a light desk, a sound desk, a media server or any other computer.',
        },
        midi: {
            name: 'MIDI',
            connection: { channel: 1 },
            help: 'Notes to the MIDI box plugged into the screen: relays, motors, pumps.',
        },
        dmx: {
            name: 'DMX',
            connection: { host: '', universe: 0, channel: 1 },
            help: 'Straight to lamps, dimmers and fog machines, through an Art-Net box on the network.',
        },
    };
    const MIDI_COMMANDS = { note_on: 'Note on', note_off: 'Note off', control_change: 'Control change' };

    const protocolOf = (cue) => (['osc', 'dmx'].includes(cue.protocol) ? cue.protocol : 'midi');

    /* The oldest MIDI cues say only how hard: 0 is off. */
    const midiCommand = (cue) => cue.type || (Number(cue.velocity) > 0 ? 'note_on' : 'note_off');

    /* ---------- In words ---------- */

    const isPlainWord = (text) => /^[^\s,"'[\]{}][^,"[\]{}]*$/.test(text) && readValue(text) === text;

    function readValue(text) {
        if (text === 'true') return true;
        if (text === 'false') return false;
        if (text === 'null') return null;
        return text !== '' && Number.isFinite(Number(text)) ? Number(text) : text;
    }

    function formatValues(args) {
        return (args || [])
            .map((value) => (typeof value === 'string' && isPlainWord(value.trim()) && value === value.trim() ? value : JSON.stringify(value)))
            .join(', ');
    }

    /* Exactly what is sent. */
    function message(cue) {
        switch (protocolOf(cue)) {
            case 'osc': return `${cue.address || ''} ${formatValues(cue.args)}`.trim();
            case 'dmx': return `Channel ${cue.channel} to ${(cue.values || []).join(', ')}${cue.fade ? ` in ${cue.fade} s` : ''}`;
            default:
        }
        switch (midiCommand(cue)) {
            case 'note_on': return `Note ${cue.note} on`;
            case 'note_off': return `Note ${cue.note} off`;
            case 'control_change': return `Control ${cue.control} to ${cue.value}`;
            default: return String(cue.type);
        }
    }

    /* true: switches something on. false: off. null: neither, a plain event. */
    function switches(cue) {
        const protocol = protocolOf(cue);
        if (protocol === 'dmx') return (cue.values || []).some((value) => value > 0);
        if (protocol === 'midi' && midiCommand(cue) === 'note_off') return false;
        if (protocol === 'midi' && midiCommand(cue) === 'note_on') return Number(cue.velocity ?? 127) > 0;
        const value = protocol === 'midi' ? cue.value : (cue.args?.length === 1 ? cue.args[0] : null);
        if (typeof value === 'boolean') return value;
        return typeof value === 'number' ? value > 0 : null;
    }

    /* On or off and nothing in between, so "Motor on" says it all. */
    function isPlainSwitch(cue) {
        switch (protocolOf(cue)) {
            case 'osc': return cue.args?.length === 1 && [0, 1, true, false].includes(cue.args[0]);
            case 'dmx': return (cue.values || []).every((value) => value === 255) || !switches(cue);
            default: return midiCommand(cue) !== 'control_change';
        }
    }

    const autoName = (cue) => (isPlainSwitch(cue) ? `${cue.lane} ${switches(cue) ? 'on' : 'off'}` : message(cue) || 'Cue');
    const name = (cue) => cue.label || cue.description || autoName(cue);

    /* What is being switched: two cues with the same target belong to one bar. */
    function target(cue) {
        switch (protocolOf(cue)) {
            case 'osc': return `${cue.host}:${cue.port}${cue.address}`;
            case 'dmx': return `${cue.host}/${cue.universe}/${cue.channel}`;
            default: return `${cue.channel ?? 1}/${midiCommand(cue) === 'control_change' ? `c${cue.control}` : `n${cue.note}`}`;
        }
    }

    /* ---------- Layers ---------- */

    /* The part of a cue or a layer that says where the messages go. */
    function connectionOf(item, protocol) {
        const standard = PROTOCOLS[protocol].connection;
        return Object.fromEntries(Object.keys(standard).map((key) => [key, item[key] ?? standard[key]]));
    }

    const connect = (layer, cue) => Object.assign(cue, connectionOf(layer, layer.protocol));

    const fits = (layer, cue) => layer.protocol === protocolOf(cue)
        && JSON.stringify(connectionOf(layer, layer.protocol)) === JSON.stringify(connectionOf(cue, layer.protocol));

    /* A name for a cue that nobody has put on a layer: /lights/scene is Lights. */
    function guessLayer(cue) {
        const protocol = protocolOf(cue);
        if (protocol === 'dmx') return `Channel ${cue.channel}`;
        if (protocol === 'osc') {
            const first = String(cue.address || '').split('/').find(Boolean) || 'Messages';
            const words = first.replace(/[_-]+/g, ' ');
            return words.charAt(0).toUpperCase() + words.slice(1);
        }
        if (midiCommand(cue) === 'control_change') return `Control ${cue.control}`;
        // Notes 60 to 71 are the twelve outputs of the relay box.
        return cue.note >= 60 && cue.note <= 71 ? `Output ${cue.note - 59}` : `Note ${cue.note}`;
    }

    /* Put every cue on a layer, making the layers that are missing: timelines from
       before layers, and from the USB stick, have none. One layer, one connection. */
    function sortIntoLayers(layers, cues) {
        const known = layers.length;
        cues.forEach((cue) => {
            const wanted = (typeof cue.lane === 'string' && cue.lane.trim().slice(0, 56)) || guessLayer(cue).slice(0, 56);
            let lane = wanted;
            for (let number = 2; layers.some((layer) => layer.name === lane && !fits(layer, cue)); number += 1) lane = `${wanted} ${number}`;
            cue.lane = lane;
            if (!layers.some((layer) => layer.name === lane)) {
                const protocol = protocolOf(cue);
                layers.push({ name: lane, protocol, ...connectionOf(cue, protocol) });
            }
        });
        const found = layers.splice(known);
        layers.push(...found.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' })));
    }

    function freeName(layers, wanted) {
        let free = wanted;
        for (let number = 2; layers.some((layer) => layer.name === free); number += 1) free = `${wanted} ${number}`;
        return free;
    }

    /* A connection for a new layer: the one used last, as it is probably the same
       desk or box. The next lamp is on the next channel. */
    function newConnection(layers, protocol) {
        const last = layers.findLast((layer) => layer.protocol === protocol);
        const connection = connectionOf(last || {}, protocol);
        if (last && protocol === 'dmx') connection.channel = Math.min(512, connection.channel + 1);
        return connection;
    }

    /* ---------- Commands ---------- */

    /* "On" or "off" for a layer that has no cue to copy. */
    function command(layer, on) {
        const slug = layer.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');
        return connect(layer, {
            osc: () => ({ protocol: 'osc', address: `/${slug || 'cue'}`, args: [on ? 1 : 0] }),
            midi: () => midi(on ? 'note_on' : 'note_off'),
            dmx: () => ({ protocol: 'dmx', values: [on ? 255 : 0], fade: 0 }),
        }[layer.protocol]());
    }

    function midi(type, number = 60) {
        return {
            note_on: { type, note: number, velocity: 127 },
            note_off: { type, note: number, velocity: 0 },
            control_change: { type, control: number, value: 127 },
        }[type];
    }

    /* Only the command of a cue, without its time and names. */
    function copyCommand({ id, time, label, description, lane, ...rest }) {
        return rest;
    }

    function opposite(cue) {
        const on = switches(cue);
        const copy = copyOf(cue);
        if (copy.protocol === 'osc') copy.args = [typeof copy.args[0] === 'boolean' ? !on : Number(!on)];
        else if (copy.protocol === 'dmx') copy.values = copy.values.map(() => (on ? 0 : 255));
        else Object.assign(copy, midi(on ? 'note_off' : 'note_on', cue.note));
        return copy;
    }

    const copyOf = (cue) => JSON.parse(JSON.stringify(copyCommand(cue)));

    /* On or off, the way this layer did it before: the same strength, colour, fade. */
    function switchCommand(layer, cues, on) {
        const own = cues.filter((cue) => cue.lane === layer.name);
        const example = own.findLast((cue) => switches(cue) === on);
        if (example) return copyOf(example);
        const other = own.findLast((cue) => switches(cue) === !on && (isPlainSwitch(cue) || protocolOf(cue) === 'dmx'));
        return other ? opposite(other) : command(layer, on);
    }

    /* The likeliest next command on a layer: off after on, on after off. */
    function nextCommand(layer, cues, time) {
        const own = cues.filter((cue) => cue.lane === layer.name).sort((a, b) => a.time - b.time);
        if (!own.length) return command(layer, true);
        const before = own.findLast((cue) => cue.time <= time);
        // Nothing is on yet, so there is nothing to switch off.
        if (!before) return copyOf(own.find((cue) => switches(cue)) || own[0]);
        const on = switches(before);
        if (on === null || (!isPlainSwitch(before) && protocolOf(before) !== 'dmx')) return copyOf(before);
        const example = own.findLast((cue) => switches(cue) === !on && target(cue) === target(before));
        return example ? copyOf(example) : opposite(before);
    }

    return {
        PROTOCOLS, MIDI_COMMANDS, autoName, command, connect, connectionOf, formatValues, freeName, message, midi,
        midiCommand, name, newConnection, nextCommand, protocolOf, readValue, sortIntoLayers, switchCommand, switches, target,
    };
})();
