#include <stdio.h>
#include <stdlib.h>

#define MAP_W 24
#define MAP_H 12
#define MAX_MONSTERS 6

int getchar(void);

struct Monster {
    int x;
    int y;
    int hp;
    int alive;
    int kind;
};

char dungeon[MAP_H][MAP_W];
char seen[MAP_H][MAP_W];
struct Monster monsters[MAX_MONSTERS];
int player_x = 1;
int player_y = 1;
int player_hp = 20;
int player_max_hp = 20;
int fireballs = 3;
int heals = 2;
int random_state = 7;
int score = 0;
char event_text[256];

void set_event(const char *text) {
    int i = 0;
    while (text[i] != 0 && i < 255) {
        event_text[i] = text[i];
        i++;
    }
    event_text[i] = 0;
}

void report_event(const char *text) {
    set_event(text);
    printf("%s\n", text);
}

void terminal_raw(void) {
    system("stty -icanon -echo min 1 time 0 2>/dev/null");
}

void terminal_restore(void) {
    system("stty icanon echo min 1 time 0 2>/dev/null");
}

int next_random(void) {
    random_state = (random_state * 110 + 123) % 32749;
    return random_state;
}

int distance(int ax, int ay, int bx, int by) {
    int dx = ax - bx;
    int dy = ay - by;
    if (dx < 0) dx = -dx;
    if (dy < 0) dy = -dy;
    return dx + dy;
}

int inside(int x, int y) {
    return x >= 0 && x < MAP_W && y >= 0 && y < MAP_H;
}

int floor_at(int x, int y) {
    if (!inside(x, y)) return 0;
    return dungeon[y][x] != '#';
}

int monster_at(int x, int y) {
    int i;
    for (i = 0; i < MAX_MONSTERS; i++) {
        if (monsters[i].alive && monsters[i].x == x && monsters[i].y == y) {
            return i;
        }
    }
    return -1;
}

int monsters_alive(void) {
    int i;
    int count = 0;
    for (i = 0; i < MAX_MONSTERS; i++) {
        if (monsters[i].alive) count++;
    }
    return count;
}

void add_monster(int index, int x, int y, int kind, int hp) {
    monsters[index].x = x;
    monsters[index].y = y;
    monsters[index].kind = kind;
    monsters[index].hp = hp;
    monsters[index].alive = 1;
}

void reveal(void) {
    int x;
    int y;
    for (y = player_y - 2; y <= player_y + 2; y++) {
        for (x = player_x - 2; x <= player_x + 2; x++) {
            if (inside(x, y)) seen[y][x] = 1;
        }
    }
}

void init_game(void) {
    int x;
    int y;
    for (y = 0; y < MAP_H; y++) {
        for (x = 0; x < MAP_W; x++) {
            dungeon[y][x] = '.';
            seen[y][x] = 0;
        }
    }
    for (x = 0; x < MAP_W; x++) {
        dungeon[0][x] = '#';
        dungeon[MAP_H - 1][x] = '#';
    }
    for (y = 0; y < MAP_H; y++) {
        dungeon[y][0] = '#';
        dungeon[y][MAP_W - 1] = '#';
    }
    for (y = 1; y < MAP_H - 1; y++) {
        if (y != 4 && y != 8) dungeon[y][6] = '#';
        if (y != 3 && y != 9) dungeon[y][12] = '#';
        if (y != 5 && y != 10) dungeon[y][18] = '#';
    }
    player_x = 1;
    player_y = 1;
    player_hp = player_max_hp;
    fireballs = 3;
    heals = 2;
    score = 0;
    random_state = 7;
    set_event("Explore the dungeon.");
    add_monster(0, 2, 1, 0, 5);
    add_monster(1, 8, 3, 1, 5);
    add_monster(2, 15, 7, 2, 4);
    add_monster(3, 5, 8, 0, 3);
    add_monster(4, 12, 5, 1, 5);
    add_monster(5, 20, 9, 2, 4);
    reveal();
}

void draw(void) {
    int x;
    int y;
    int i;
    char row[MAP_W + 1];
    printf("\033[2J\033[H");
    for (y = 0; y < MAP_H; y++) {
        for (x = 0; x < MAP_W; x++) {
            if (!seen[y][x]) {
                row[x] = ' ';
            } else if (x == player_x && y == player_y) {
                row[x] = '@';
            } else {
                row[x] = dungeon[y][x];
            }
        }
        for (i = 0; i < MAX_MONSTERS; i++) {
            if (monsters[i].alive && monsters[i].y == y &&
                monsters[i].x >= 0 && monsters[i].x < MAP_W &&
                monsters[i].y >= 0 && monsters[i].y < MAP_H &&
                seen[monsters[i].y][monsters[i].x]) {
                if (monsters[i].kind == 0) row[monsters[i].x] = 'G';
                if (monsters[i].kind == 1) row[monsters[i].x] = 'O';
                if (monsters[i].kind == 2) row[monsters[i].x] = 'S';
            }
        }
        row[MAP_W] = 0;
        printf("%s\n", row);
    }
    printf("HP: %d/%d  Fireballs: %d  Heals: %d  Score: %d\n",
           player_hp, player_max_hp, fireballs, heals, score);
    printf("\033[7mEvent: %s\033[0m\n", event_text);
    printf("WASD move/bump attack  r bow  1 fireball  2 heal  q quit\n");
}

int nearest_monster(int range) {
    int i;
    int best = -1;
    int best_distance = 9999;
    int d;
    for (i = 0; i < MAX_MONSTERS; i++) {
        if (!monsters[i].alive) continue;
        if (!seen[monsters[i].y][monsters[i].x]) continue;
        d = distance(player_x, player_y, monsters[i].x, monsters[i].y);
        if (d <= range && d < best_distance) {
            best = i;
            best_distance = d;
        }
    }
    return best;
}

void hit_message(const char *name, int damage) {
    sprintf(event_text, "You hit %s for %d damage!", name, damage);
    printf("%s\n", event_text);
}

void melee_attack(int index) {
    const char *name = "goblin";
    int damage;
    if (monsters[index].kind == 1) name = "orc";
    if (monsters[index].kind == 2) name = "skeleton";
    if (next_random() % 5 == 0) {
        sprintf(event_text, "You miss the %s!", name);
        printf("%s\n", event_text);
        return;
    }
    damage = next_random() % 3 + 2;
    monsters[index].hp -= damage;
    hit_message(name, damage);
    if (monsters[index].hp <= 0) {
        monsters[index].alive = 0;
        score += 10;
        sprintf(event_text, "The %s is defeated!", name);
        printf("%s\n", event_text);
    }
}

void ranged_attack(void) {
    int index = nearest_monster(7);
    int damage;
    const char *name;
    if (index < 0) {
        report_event("No visible target for your bow.");
        return;
    }
    name = monsters[index].kind == 0 ? "goblin" : monsters[index].kind == 1 ? "orc" : "skeleton";
    if (next_random() % 4 == 0) {
        sprintf(event_text, "Your arrow misses the %s!", name);
        printf("%s\n", event_text);
        return;
    }
    damage = next_random() % 2 + 2;
    monsters[index].hp -= damage;
    hit_message(name, damage);
    if (monsters[index].hp <= 0) {
        monsters[index].alive = 0;
        score += 10;
        sprintf(event_text, "The %s is defeated!", name);
        printf("%s\n", event_text);
    }
}

void fireball(void) {
    int index = nearest_monster(5);
    int damage;
    const char *name;
    if (index < 0) {
        report_event("No visible target for a fireball.");
        return;
    }
    if (fireballs <= 0) {
        report_event("You have no fireballs left.");
        return;
    }
    name = monsters[index].kind == 0 ? "goblin" : monsters[index].kind == 1 ? "orc" : "skeleton";
    fireballs--;
    if (next_random() % 6 == 0) {
        sprintf(event_text, "Your fireball misses the %s!", name);
        printf("%s\n", event_text);
        return;
    }
    damage = 4 + next_random() % 2;
    monsters[index].hp -= damage;
    sprintf(event_text, "Fireball hits %s for %d damage!", name, damage);
    printf("\033[1;33m%s\033[0m\n", event_text);
    if (monsters[index].hp <= 0) {
        monsters[index].alive = 0;
        score += 15;
        sprintf(event_text, "The %s is defeated!", name);
        printf("%s\n", event_text);
    }
}

void heal_player(void) {
    if (heals <= 0) {
        report_event("You have no healing spells left.");
        return;
    }
    if (player_hp >= player_max_hp) {
        report_event("You are already at full health.");
        return;
    }
    heals--;
    player_hp += 3;
    if (player_hp > player_max_hp) player_hp = player_max_hp;
    report_event("You recover 3 HP.");
}

void monster_attack(struct Monster *monster) {
    const char *name = monster->kind == 1 ? "orc" : monster->kind == 2 ? "skeleton" : "goblin";
    int damage;
    if (next_random() % 4 == 0) {
        sprintf(event_text, "The %s misses you!", name);
        printf("%s\n", event_text);
        return;
    }
    damage = monster->kind == 1 ? 2 : 1;
    player_hp -= damage;
    sprintf(event_text, "The %s hits you for %d damage!", name, damage);
    printf("\033[1;31m%s\033[0m\n", event_text);
}

void monster_turn(void) {
    int i;
    int dx;
    int dy;
    int target_x;
    int target_y;
    for (i = 0; i < MAX_MONSTERS; i++) {
        if (!monsters[i].alive) continue;
        if (distance(player_x, player_y, monsters[i].x, monsters[i].y) > 6) continue;
        if (distance(player_x, player_y, monsters[i].x, monsters[i].y) == 1) {
            monster_attack(&monsters[i]);
            continue;
        }
        if (next_random() % 4 == 0) continue;
        dx = player_x - monsters[i].x;
        dy = player_y - monsters[i].y;
        target_x = monsters[i].x;
        target_y = monsters[i].y;
        if (dx != 0) target_x += dx > 0 ? 1 : -1;
        else if (dy != 0) target_y += dy > 0 ? 1 : -1;
        if (floor_at(target_x, target_y) && monster_at(target_x, target_y) < 0 &&
            !(target_x == player_x && target_y == player_y)) {
            monsters[i].x = target_x;
            monsters[i].y = target_y;
        }
    }
}

int try_move(int dx, int dy) {
    int x = player_x + dx;
    int y = player_y + dy;
    int index = monster_at(x, y);
    if (index >= 0) {
        melee_attack(index);
        return 1;
    }
    if (!floor_at(x, y)) {
        report_event("You bump into a wall.");
        return 0;
    }
    player_x = x;
    player_y = y;
    reveal();
    return 1;
}

int read_command(void) {
    int command;
    do {
        command = getchar();
    } while (command == '\n' || command == '\r' || command == ' ' || command == '\t');
    return command;
}

int main(void) {
    int command;
    int turn;
    terminal_raw();
    init_game();
    printf("\033[?25l");
    while (player_hp > 0 && monsters_alive() > 0) {
        draw();
        printf("Command: ");
        fflush(0);
        command = read_command();
        if (command == 'q' || command == -1) break;
        turn = 0;
        if (command == 'w') turn = try_move(0, -1);
        else if (command == 'a') turn = try_move(-1, 0);
        else if (command == 's') turn = try_move(0, 1);
        else if (command == 'd') turn = try_move(1, 0);
        else if (command == 'r') { ranged_attack(); turn = 1; }
        else if (command == '1') { fireball(); turn = 1; }
        else if (command == '2') { heal_player(); turn = 1; }
        else if (command == '?') {
            printf("Explore with WASD. Bump monsters to use your sword.\n");
            printf("r fires your bow, 1 casts fireball, 2 heals, q quits.\n");
        } else {
            report_event("Unknown command.");
        }
        if (turn) monster_turn();
    }
    printf("\033[?25h");
    terminal_restore();
    if (player_hp <= 0) printf("Game over. Your adventurer has fallen.\n");
    else if (monsters_alive() == 0) printf("Victory! All monsters are defeated. Score: %d\n", score);
    else printf("You leave the dungeon. Score: %d\n", score);
    return 0;
}
